"""
Advances: an artisan asks for part of a paid job's money before it's done (e.g. for materials), saying what
it's for. The customer confirms it's genuine, then an admin releases it. Released money is added to the
artisan's wallet and, when their bank account is verified, sent straight to it.

    PENDING (customer to confirm) -> APPROVED (staff to release) -> RELEASED
    -> DECLINED (by the customer) / REJECTED (by staff) / CANCELLED (artisan withdrew it, or the job moved on)
"""
import logging
import uuid
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404
from django.utils import timezone
from rest_framework import mixins, response, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAdminUser, IsAuthenticated

from main.models import BankDetails, Notification, User
from main.permissions import IsStaffAdmin
from services.advances import (
    RELEASE_STATUSES, acknowledgement_text, advance_available, advance_cap, can_request_advance,
)
from services.models.job_models import AdvanceRequest, BookArtisan, Transaction, Withdrawal
from services.serializers.job_serializers import (
    AdminAdvanceSerializer, AdvanceRequestSerializer, ApproveAdvanceSerializer, DeclineAdvanceSerializer,
    RejectAdvanceSerializer, RequestAdvanceSerializer,
)
from services.views.payouts import OPEN_WITHDRAWAL_STATUSES, send_withdrawal

logger = logging.getLogger('services')

ADVANCE_FILTERS = {
    "with_customer": Q(status="PENDING"),
    "awaiting": Q(status="APPROVED"),
    "released": Q(status="RELEASED"),
    "closed": Q(status__in=("DECLINED", "REJECTED", "CANCELLED")),
}


def notify(user, message, side):
    Notification.objects.create(recipient=user, message=message, side=side, notification_type="PAYMENT")


def bad_request(detail):
    return response.Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)


def lock_advance(pk, **filters):
    advance = (AdvanceRequest.objects.select_for_update(of=("self",))
               .select_related("booking", "booking__client", "artisan").filter(pk=pk, **filters).first())
    if advance is None:
        raise Http404
    # Lock the job too, so its status and other advances can't change underneath us
    advance.booking = BookArtisan.objects.select_for_update(of=("self",)).select_related("client", "artisan").get(pk=advance.booking_id)
    return advance


# ─────────────────────────────────────────────
# CUSTOMER AND ARTISAN
# ─────────────────────────────────────────────
class AdvanceRequestViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """
    The artisan asks (create) or withdraws (cancel); the customer confirms (approve) or declines.
    Each sees the requests on their own jobs.
    """
    permission_classes = [IsAuthenticated]
    serializer_class = AdvanceRequestSerializer

    def get_queryset(self):
        user = self.request.user
        mine = Q(artisan=user) if user.side == "ARTISAN" else Q(booking__client=user)
        return AdvanceRequest.objects.filter(mine).select_related("withdrawal")

    def create(self, request):
        if request.user.side != "ARTISAN":
            return response.Response({"detail": "Only the artisan on a job can ask for an advance."}, status=status.HTTP_403_FORBIDDEN)
        serializer = RequestAdvanceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        amount, reason = serializer.validated_data["amount"], serializer.validated_data["reason"]

        with transaction.atomic():
            booking = (BookArtisan.objects.select_for_update(of=("self",)).select_related("client", "artisan")
                       .filter(pk=serializer.validated_data["booking"], artisan=request.user).first())
            if booking is None:
                raise Http404
            if not can_request_advance(booking):
                return bad_request("You can ask for an advance once the customer has paid, until you mark the job done.")
            if booking.advance_requests.filter(status__in=AdvanceRequest.OPEN_STATUSES).exists():
                return bad_request("You already have an advance request open on this job. Wait for it to be settled, or withdraw it.")
            available = advance_available(booking)
            if amount > available:
                return response.Response({"amount": [
                    f"You can ask for up to ₦{available:,} (half of the ₦{advance_cap(booking) * 2:,} paid for this job, "
                    f"less advances you've already had)." if available else
                    "You've already had the most that can be advanced on this job."
                ]}, status=status.HTTP_400_BAD_REQUEST)
            advance = AdvanceRequest.objects.create(booking=booking, artisan=request.user, amount=amount, reason=reason)
            notify(booking.client, f"{request.user.first_name} asked for ₦{amount:,} of your job's payment upfront: \"{reason}\". "
                                   f"Please confirm it's genuine or decline it in your bookings.", side="USER")
        logger.info(f"Advance {advance.id} of ₦{amount} requested on booking {booking.id} by {request.user.email}")
        return response.Response(self.get_serializer(advance).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        with transaction.atomic():
            advance = lock_advance(pk, artisan=request.user)
            if advance.status not in AdvanceRequest.OPEN_STATUSES:
                return bad_request("This request has already been settled.")
            advance.status = "CANCELLED"
            advance.note = "Withdrawn by the artisan."
            advance.save(update_fields=["status", "note"])
            notify(advance.booking.client, f"{advance.artisan.first_name} withdrew their request for a ₦{advance.amount:,} advance.", side="USER")
        return response.Response(self.get_serializer(advance).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        with transaction.atomic():
            advance = lock_advance(pk, booking__client=request.user)
            if advance.status != "PENDING":
                return bad_request("This request has already been settled.")
            if advance.booking.status not in RELEASE_STATUSES:
                return bad_request("This job has moved on, so the advance can't be paid now.")
            # They must tick that they've checked what the money is for; what they agreed to is kept as evidence
            ApproveAdvanceSerializer(data=request.data).is_valid(raise_exception=True)
            now = timezone.now()
            advance.status = "APPROVED"
            advance.customer_responded_at = now
            advance.customer_acknowledgement = acknowledgement_text(advance)
            advance.customer_acknowledged_at = now
            advance.save(update_fields=["status", "customer_responded_at", "customer_acknowledgement",
                                        "customer_acknowledged_at"])
            notify(advance.artisan, f"{advance.booking.client.first_name} confirmed your request for a ₦{advance.amount:,} advance. "
                                    f"Our team will release it shortly.", side="ARTISAN")
        logger.info(f"Advance {advance.id} confirmed by the customer")
        return response.Response(self.get_serializer(advance).data)

    @action(detail=True, methods=["post"])
    def decline(self, request, pk=None):
        serializer = DeclineAdvanceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data.get("reason", "")
        with transaction.atomic():
            advance = lock_advance(pk, booking__client=request.user)
            if advance.status != "PENDING":
                return bad_request("This request has already been settled.")
            advance.status = "DECLINED"
            advance.customer_responded_at = timezone.now()
            advance.note = reason
            advance.save(update_fields=["status", "customer_responded_at", "note"])
            notify(advance.artisan, f"{advance.booking.client.first_name} declined your request for a ₦{advance.amount:,} advance."
                                    + (f" Reason: {reason}" if reason else ""), side="ARTISAN")
        return response.Response(self.get_serializer(advance).data)


# ─────────────────────────────────────────────
# STAFF
# ─────────────────────────────────────────────
class AdminAdvanceViewSet(viewsets.ReadOnlyModelViewSet):
    """Every advance request by stage; admins release the ones customers confirmed, or reject them"""
    permission_classes = [IsAdminUser]
    serializer_class = AdminAdvanceSerializer

    def get_permissions(self):
        # Paying out money is an admin decision
        if self.action in ("release", "reject"):
            return [IsStaffAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        queryset = (AdvanceRequest.objects.select_related("artisan", "booking__client", "reviewed_by", "withdrawal")
                    .prefetch_related("booking__services"))
        status_filter = ADVANCE_FILTERS.get(self.request.query_params.get("status", ""))
        return queryset.filter(status_filter) if status_filter is not None else queryset

    @action(detail=False, methods=["get"])
    def counts(self, request):
        return response.Response(AdvanceRequest.objects.aggregate(
            all=Count("pk"), **{name: Count("pk", filter=condition) for name, condition in ADVANCE_FILTERS.items()}
        ))

    @action(detail=True, methods=["post"])
    def release(self, request, pk=None):
        withdrawal = None
        with transaction.atomic():
            advance = lock_advance(pk)
            booking = advance.booking
            if advance.status != "APPROVED":
                return bad_request("Only a request the customer has confirmed can be released.")
            if booking.status not in RELEASE_STATUSES:
                return bad_request(f"This job is {booking.status}, so the advance can't be released.")
            if advance.amount > advance_available(booking, exclude=advance):
                return bad_request("This would advance more than half of what the customer paid.")

            now = timezone.now()
            artisan = User.objects.select_for_update().get(pk=advance.artisan_id)
            artisan.wallet_balance = (artisan.wallet_balance + advance.amount).quantize(Decimal('0.01'))
            Transaction.objects.create(
                artisan=artisan, booking=booking, gross_amount=advance.amount, platform_fee=Decimal('0'),
                vat=Decimal('0'), net_amount=advance.amount, transaction_type='ADVANCE',
            )
            advance.status = "RELEASED"
            advance.reviewed_by = request.user
            advance.reviewed_at = now
            advance.released_at = now

            # Send it straight to their bank when we can, so they don't wait for a withdrawal too
            bank = BankDetails.objects.filter(artisan=artisan).exclude(recipient_code="").first()
            if bank and not Withdrawal.objects.filter(artisan=artisan, status__in=OPEN_WITHDRAWAL_STATUSES).exists():
                artisan.wallet_balance = (artisan.wallet_balance - advance.amount).quantize(Decimal('0.01'))
                withdrawal = Withdrawal.objects.create(
                    artisan=artisan, amount=advance.amount, status="PROCESSING",
                    bank_name=bank.name, account_number=bank.account_number, account_name=bank.account_name,
                    recipient_code=bank.recipient_code, reference=f"withdrawal_{uuid.uuid4().hex}",
                    reviewed_by=request.user, reviewed_at=now,
                )
                advance.withdrawal = withdrawal
            artisan.save(update_fields=["wallet_balance"])
            advance.save()

            notify(booking.client, f"We've released ₦{advance.amount:,} of your payment to {artisan.first_name} as the advance "
                                   f"you confirmed. We're holding the rest until the job is done.", side="USER")
            if withdrawal is None:
                notify(artisan, f"Your ₦{advance.amount:,} advance has been added to your balance. You can withdraw it now.", side="ARTISAN")
            else:
                notify(artisan, f"Your ₦{advance.amount:,} advance has been released and is on its way to your "
                                f"{bank.name} account.", side="ARTISAN")

        # The transfer goes outside the transaction; a refusal puts the money back in the wallet
        if withdrawal is not None:
            send_withdrawal(withdrawal.pk, "Handwork Expert job advance")
        logger.info(f"Advance {advance.id} released by {request.user.email}")
        return response.Response(self.get_serializer(self.get_queryset().get(pk=advance.pk)).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        serializer = RejectAdvanceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"]
        with transaction.atomic():
            advance = lock_advance(pk)
            if advance.status not in AdvanceRequest.OPEN_STATUSES:
                return bad_request("This request has already been settled.")
            advance.status = "REJECTED"
            advance.note = reason
            advance.reviewed_by = request.user
            advance.reviewed_at = timezone.now()
            advance.save(update_fields=["status", "note", "reviewed_by", "reviewed_at"])
            notify(advance.artisan, f"Your request for a ₦{advance.amount:,} advance wasn't approved: {reason}", side="ARTISAN")
            notify(advance.booking.client, f"We didn't release the ₦{advance.amount:,} advance {advance.artisan.first_name} "
                                           f"asked for. Your payment stays with us until the job is done.", side="USER")
        logger.info(f"Advance {advance.id} rejected by {request.user.email}")
        return response.Response(self.get_serializer(self.get_queryset().get(pk=advance.pk)).data)
