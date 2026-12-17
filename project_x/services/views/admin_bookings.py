"""
Staff view of every booking, and settling problems customers report. A reported problem (Disputed) holds
the payment until staff either pay the artisan (Released) or refund the customer through Paystack (Refunded).
"""
import logging
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404
from django.utils import timezone
from rest_framework import response, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAdminUser

from chat.models import Message
from chat.serializers import MessageSerializer
from main.models import Notification
from main.permissions import IsStaffAdmin
from main.paystack import PaystackError, refund_charge
from main.models import User
from services.advances import advanced_total, amount_paid
from services.models.job_models import BookArtisan, Transaction
from services.serializers.job_serializers import AdminBookingSerializer, ResolveDisputeSerializer
from services.views.job_process import release_booking

logger = logging.getLogger('services')

BOOKING_FILTERS = {
    "disputed": Q(status="Disputed"),
    "requested": Q(status="Pending"),
    "awaiting_payment": Q(status="Accepted"),
    "in_progress": Q(status__in=("Paid", "Deposit Paid", "In Progress", "Completed")),
    "done": Q(status__in=("Released", "Paid in Full", "Refunded")),
    "closed": Q(status__in=("Declined", "Cancelled")),
}


class AdminBookingViewSet(viewsets.ReadOnlyModelViewSet):
    """Every booking by stage, and `resolve` for reported problems"""
    permission_classes = [IsAdminUser]
    serializer_class = AdminBookingSerializer

    def get_permissions(self):
        # Refunding or paying out a reported problem is an admin decision
        if self.action == "resolve":
            return [IsStaffAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        queryset = (BookArtisan.objects.select_related("client", "artisan", "resolved_by")
                    .prefetch_related("services", "advance_requests__withdrawal").order_by("-created_at"))
        status_filter = BOOKING_FILTERS.get(self.request.query_params.get("status", ""))
        return queryset.filter(status_filter) if status_filter is not None else queryset

    @action(detail=False, methods=["get"])
    def counts(self, request):
        return response.Response(BookArtisan.objects.aggregate(
            all=Count("pk"), **{name: Count("pk", filter=condition) for name, condition in BOOKING_FILTERS.items()}
        ))

    @action(detail=True, methods=["get"])
    def messages(self, request, pk=None):
        """The booking's chat, read-only for staff (e.g. to settle a reported problem)"""
        booking = self.get_object()
        messages = Message.objects.filter(booking=booking).select_related("sender").order_by("timestamp", "id")
        return response.Response(MessageSerializer(messages, many=True, context={"staff": True}).data)

    @action(detail=True, methods=["post"])
    def resolve(self, request, pk=None):
        serializer = ResolveDisputeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        outcome, note = serializer.validated_data["outcome"], serializer.validated_data["note"]
        recover_advance = serializer.validated_data["recover_advance"]

        with transaction.atomic():
            booking = (BookArtisan.objects.select_for_update(of=("self",)).select_related("client", "artisan")
                       .filter(pk=pk).first())
            if booking is None:
                raise Http404
            if booking.status != "Disputed":
                return response.Response({"detail": "This booking has no open problem."}, status=status.HTTP_400_BAD_REQUEST)

            if outcome == "refund":
                if not booking.payment_reference:
                    return response.Response(
                        {"detail": "We don't have this payment's Paystack reference. Refund it in the Paystack dashboard."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                # Advances already released went to the artisan, so only the rest is refunded, unless staff take
                # them back from the artisan's wallet first
                paid, advanced = amount_paid(booking), advanced_total(booking)
                artisan = None
                if advanced and recover_advance:
                    artisan = User.objects.select_for_update().get(pk=booking.artisan_id)
                    if artisan.wallet_balance < advanced:
                        return response.Response({"detail": (
                            f"Only ₦{artisan.wallet_balance:,} of the ₦{advanced:,} advance is in the artisan's wallet. "
                            f"Refund without taking it back, or recover it from them another way."
                        )}, status=status.HTTP_400_BAD_REQUEST)
                refund_amount = paid if (artisan or not advanced) else paid - advanced
                try:
                    refund_charge(booking.payment_reference, None if refund_amount == paid else refund_amount)
                except PaystackError as error:
                    return response.Response({"detail": f"Paystack: {error}"}, status=status.HTTP_400_BAD_REQUEST)
                if artisan is not None:
                    artisan.wallet_balance = (artisan.wallet_balance - advanced).quantize(Decimal('0.01'))
                    artisan.save(update_fields=["wallet_balance"])
                    Transaction.objects.create(
                        artisan=artisan, booking=booking, gross_amount=advanced, platform_fee=Decimal('0'),
                        vat=Decimal('0'), net_amount=advanced, transaction_type='ADVANCE_BACK',
                    )

            booking.resolved_at = timezone.now()
            booking.resolved_by = request.user
            booking.resolution_note = note
            if outcome == "release":
                release_booking(booking, client_message=(
                    f"We've looked into the problem you reported and paid {booking.artisan.first_name} for the job. {note}"
                ))
            else:
                booking.status = "Refunded"
                booking.save()
                # A referral discount spent on it can be used again
                from referrals.rewards import return_customer_discount
                return_customer_discount(booking)
                kept = f" The ₦{advanced:,} advance already paid to the artisan isn't included." if refund_amount < paid else ""
                Notification.objects.create(
                    recipient=booking.client,
                    side="USER",
                    message=f"We've refunded ₦{refund_amount:,} for the problem you reported. "
                            f"It can take a few days to reach your account.{kept} {note}",
                    notification_type="PAYMENT"
                )
                if booking.artisan:
                    taken = f" We've taken back the ₦{advanced:,} advance from your balance." if artisan is not None else ""
                    Notification.objects.create(
                        recipient=booking.artisan,
                        side="ARTISAN",
                        message=f"We refunded {booking.client.first_name} for the job you were booked for.{taken} {note}",
                        notification_type="BOOKING"
                    )
        logger.info(f"Problem on booking {booking.id} resolved by {request.user.email}: {outcome}")
        return response.Response(self.get_serializer(booking).data)
