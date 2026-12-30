"""
Paying artisans. A customer's confirmation credits the artisan's wallet (job_process.release_booking);
from there the artisan asks to withdraw, staff approve, and Paystack sends the money to their bank.

    PENDING (money held from the wallet) -> PROCESSING (sent to Paystack) -> PAID
                                         -> REJECTED (by staff; refunded)    -> FAILED (refunded)
"""
import logging
import uuid
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import Http404
from django.utils import timezone
from rest_framework import mixins, response, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import IsAdminUser

from main.emails import greeting, send_email
from main.models import BankDetails, Notification, User
from main.paystack import PaystackError, bank_code_for, create_recipient, resolve_account, send_transfer, verify_transfer
from main.reauth import password_problem
from main.permissions import IsArtisanPermission, IsStaffAdmin
from services.models.job_models import AdvanceRequest, BookArtisan, Transaction, Withdrawal
from services.serializers.payout_serializers import (
    AdminWithdrawalSerializer, RejectWithdrawalSerializer, RequestWithdrawalSerializer, WithdrawalSerializer,
)
from services.views.job_process import artisan_share

logger = logging.getLogger('services')

# Paid by the customer and held by us, waiting for the job to be done and confirmed
ON_THE_WAY_STATUSES = ("Paid", "In Progress", "Completed")
OPEN_WITHDRAWAL_STATUSES = ("PENDING", "PROCESSING")
WITHDRAWAL_FILTERS = {
    "pending": Q(status="PENDING"),
    "processing": Q(status="PROCESSING"),
    "paid": Q(status="PAID"),
    "unsuccessful": Q(status__in=("FAILED", "REJECTED")),
}


def ensure_recipient(bank_details):
    """
    Makes sure the account can receive transfers. Bank details saved before withdrawals existed have no
    bank code or recipient yet, so they're checked with Paystack the first time the artisan withdraws.
    """
    if bank_details.recipient_code:
        return
    code = bank_details.bank_code or bank_code_for(bank_details.name)
    if not code:
        raise PaystackError("We don't recognise your bank. Please update your bank details.")
    account_name = resolve_account(bank_details.account_number, code)
    bank_details.bank_code = code
    bank_details.account_name = account_name
    bank_details.recipient_code = create_recipient(account_name, bank_details.account_number, code)
    bank_details.verified_at = timezone.now()
    bank_details.save(update_fields=["bank_code", "account_name", "recipient_code", "verified_at"])


def refund(withdrawal, new_status, note):
    """Puts a withdrawal's money back in the wallet. Call inside a transaction with the withdrawal locked."""
    artisan = User.objects.select_for_update().get(pk=withdrawal.artisan_id)
    artisan.wallet_balance = (artisan.wallet_balance + withdrawal.amount).quantize(Decimal('0.01'))
    artisan.save(update_fields=["wallet_balance"])
    withdrawal.status = new_status
    withdrawal.note = note
    withdrawal.completed_at = timezone.now()
    withdrawal.save(update_fields=["status", "note", "completed_at"])


def notify(withdrawal, message):
    Notification.objects.create(recipient=withdrawal.artisan, side="ARTISAN", message=message, notification_type="PAYMENT")


def email_artisan(withdrawal, subject, message):
    """Emails the artisan about their withdrawal, once the change it describes is saved"""
    artisan = withdrawal.artisan
    text = f"{greeting(artisan)}\n\n{message}\n\nThe HandWorkExpert team"
    transaction.on_commit(lambda: send_email(artisan.email, subject, text))


BANK_REFUSED = "The bank didn't accept the transfer."
BANK_REVERSED = "The bank reversed the transfer."


def mark_paid(withdrawal):
    withdrawal.status = "PAID"
    withdrawal.completed_at = timezone.now()
    withdrawal.save(update_fields=["status", "completed_at"])
    notify(withdrawal, f"₦{withdrawal.amount:,} has been sent to your {withdrawal.bank_name} account.")
    email_artisan(
        withdrawal, "Your withdrawal has been sent",
        f"₦{withdrawal.amount:,} has been sent to your {withdrawal.bank_name} account ending in {withdrawal.account_number[-4:]}.\n\n"
        "If it hasn't arrived after 24 hours, please contact support.",
    )


def mark_failed(withdrawal, reason):
    refund(withdrawal, "FAILED", reason)
    notify(withdrawal, f"We couldn't send ₦{withdrawal.amount:,} to your bank, so it's back in your balance. {reason}")
    # Other reasons are about our Paystack account, which the artisan can't do anything about
    next_step = (f"{reason} Please check your bank details, then try again." if reason in (BANK_REFUSED, BANK_REVERSED)
                 else "Please try again. If it happens again, contact support.")
    email_artisan(
        withdrawal, "We couldn't send your withdrawal",
        f"We couldn't send ₦{withdrawal.amount:,} to your {withdrawal.bank_name} account, so the money is back in your "
        f"HandWorkExpert balance.\n\n{next_step}",
    )


def record_transfer(event, data):
    """Applies a Paystack transfer webhook (transfer.success / .failed / .reversed). Safe to repeat."""
    reference = data.get("reference")
    with transaction.atomic():
        withdrawal = Withdrawal.objects.select_for_update().filter(reference=reference).first()
        if withdrawal is None:
            logger.warning(f"Transfer webhook for unknown reference {reference}")
            return None
        if event == "transfer.success" and withdrawal.status == "PROCESSING":
            mark_paid(withdrawal)
        elif event in ("transfer.failed", "transfer.reversed") and withdrawal.status in ("PROCESSING", "PAID"):
            reason = BANK_REVERSED if event == "transfer.reversed" else BANK_REFUSED
            mark_failed(withdrawal, reason)
        logger.info(f"{event} for withdrawal {withdrawal.id}: now {withdrawal.status}")
        return withdrawal


# ─────────────────────────────────────────────
# ARTISAN: WALLET
# ─────────────────────────────────────────────
@api_view(['GET'])
@permission_classes([IsArtisanPermission])
def wallet(request):
    """The artisan's balance, money on the way, payout account and recent activity"""
    artisan = User.objects.get(pk=request.user.pk)
    # Advances already released, by booking: they come off what each job still has to pay
    advanced = dict(
        AdvanceRequest.objects.filter(artisan=artisan, status="RELEASED")
        .values("booking").annotate(total=Sum("amount")).values_list("booking", "total")
    )
    on_the_way = sum(
        (artisan_share(booking.agreed_amount or booking.budget) - advanced.get(booking.id, Decimal('0'))
         for booking in BookArtisan.objects.filter(artisan=artisan, status__in=ON_THE_WAY_STATUSES, deposit_paid_at__isnull=True)),
        Decimal('0'),
    )
    # An earning records the artisan's whole share of the job, advances included
    earnings = Transaction.objects.filter(artisan=artisan, transaction_type='EARNING').select_related('booking__client')
    total_earned = earnings.aggregate(total=Sum('net_amount'))['total'] or Decimal('0')

    def job_for(booking):
        return f"{booking.client.first_name} {booking.client.last_name}".strip() if booking else ""

    activity = [{
        "kind": "earning",
        "id": f"earning-{earning.id}",
        # What reached the wallet when the job was released
        "amount": earning.net_amount - advanced.get(earning.booking_id, Decimal('0')),
        "description": f"Job for {job_for(earning.booking)}" if earning.booking else "Job payment",
        "status": "PAID",
        "date": earning.created_at,
    } for earning in earnings.order_by('-created_at')[:50]]
    activity += [{
        "kind": "advance",
        "id": f"advance-{advance.id}",
        "amount": advance.amount,
        "description": f"Advance for {job_for(advance.booking)}'s job",
        "status": "PAID",
        "date": advance.released_at,
    } for advance in AdvanceRequest.objects.filter(artisan=artisan, status="RELEASED")
        .select_related('booking__client').order_by('-released_at')[:50]]
    activity += [{
        "kind": "withdrawal",
        "id": f"withdrawal-{withdrawal.id}",
        "amount": withdrawal.amount,
        "description": f"To {withdrawal.bank_name} ••{withdrawal.account_number[-4:]}",
        "status": withdrawal.status,
        "note": withdrawal.note,
        "date": withdrawal.created_at,
    } for withdrawal in Withdrawal.objects.filter(artisan=artisan)[:50]]
    # Advances staff took back from the wallet when they refunded the customer in full
    activity += [{
        "kind": "advance_back",
        "id": f"advance-back-{taken.id}",
        "amount": taken.net_amount,
        "description": f"Advance taken back: {job_for(taken.booking)}'s job was refunded",
        "status": "PAID",
        "date": taken.created_at,
    } for taken in Transaction.objects.filter(artisan=artisan, transaction_type='ADVANCE_BACK')
        .select_related('booking__client').order_by('-created_at')[:50]]
    activity.sort(key=lambda item: item["date"], reverse=True)

    bank = BankDetails.objects.filter(artisan=artisan).first()
    return response.Response({
        "available": artisan.wallet_balance,
        "on_the_way": on_the_way.quantize(Decimal('0.01')),
        "total_earned": total_earned,
        "has_open_withdrawal": Withdrawal.objects.filter(artisan=artisan, status__in=OPEN_WITHDRAWAL_STATUSES).exists(),
        "min_withdrawal": RequestWithdrawalSerializer().fields["amount"].min_value,
        "bank": bank and {
            "id": bank.id,
            "name": bank.name,
            "account_number": bank.account_number,
            "account_name": bank.account_name,
            "verified": bool(bank.recipient_code),
        },
        "activity": activity[:50],
    })


# ─────────────────────────────────────────────
# ARTISAN: WITHDRAWALS
# ─────────────────────────────────────────────
class WithdrawalViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """An artisan's own withdrawals; asking for one holds the amount until staff decide"""
    permission_classes = [IsArtisanPermission]
    serializer_class = WithdrawalSerializer

    def get_queryset(self):
        return Withdrawal.objects.filter(artisan=self.request.user)

    def create(self, request):
        serializer = RequestWithdrawalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        amount = serializer.validated_data["amount"]
        problem = password_problem(request)
        if problem:
            return problem

        bank = BankDetails.objects.filter(artisan=request.user).first()
        if bank is None:
            return response.Response({"detail": "Add your bank details before withdrawing."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            ensure_recipient(bank)
        except PaystackError as error:
            return response.Response(
                {"detail": f"We couldn't verify your bank account: {error}"}, status=status.HTTP_400_BAD_REQUEST
            )

        with transaction.atomic():
            artisan = User.objects.select_for_update().get(pk=request.user.pk)
            if Withdrawal.objects.filter(artisan=artisan, status__in=OPEN_WITHDRAWAL_STATUSES).exists():
                return response.Response(
                    {"detail": "You already have a withdrawal in progress. Please wait for it to finish."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if amount > artisan.wallet_balance:
                return response.Response(
                    {"amount": [f"You can withdraw up to ₦{artisan.wallet_balance:,}."]}, status=status.HTTP_400_BAD_REQUEST
                )
            artisan.wallet_balance = (artisan.wallet_balance - amount).quantize(Decimal('0.01'))
            artisan.save(update_fields=["wallet_balance"])
            withdrawal = Withdrawal.objects.create(
                artisan=artisan,
                amount=amount,
                bank_name=bank.name,
                account_number=bank.account_number,
                account_name=bank.account_name,
                recipient_code=bank.recipient_code,
                reference=f"withdrawal_{uuid.uuid4().hex}",
            )
        logger.info(f"Withdrawal {withdrawal.id} of ₦{amount} requested by {artisan.email}")
        return response.Response(WithdrawalSerializer(withdrawal).data, status=status.HTTP_201_CREATED)


# ─────────────────────────────────────────────
# STAFF: PAYOUTS
# ─────────────────────────────────────────────
class AdminWithdrawalViewSet(viewsets.ReadOnlyModelViewSet):
    """Staff review of withdrawals: list by status, approve (sends the transfer) or reject (refunds)"""
    permission_classes = [IsAdminUser]
    serializer_class = AdminWithdrawalSerializer

    def get_permissions(self):
        # Sending money is an admin decision; Support staff can see withdrawals but not approve or reject them
        if self.action in ("approve", "reject", "check"):
            return [IsStaffAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        queryset = Withdrawal.objects.select_related("artisan", "reviewed_by")
        status_filter = WITHDRAWAL_FILTERS.get(self.request.query_params.get("status", ""))
        return queryset.filter(status_filter) if status_filter is not None else queryset

    @action(detail=False, methods=["get"])
    def counts(self, request):
        return response.Response(Withdrawal.objects.aggregate(
            **{name: Count("pk", filter=condition) for name, condition in WITHDRAWAL_FILTERS.items()}
        ))

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        # Claim it first, in its own transaction, so two approvals can never send the money twice
        with transaction.atomic():
            withdrawal = get_withdrawal_for_update(pk)
            if withdrawal.status != "PENDING":
                return response.Response({"detail": "This withdrawal has already been handled."}, status=status.HTTP_400_BAD_REQUEST)
            withdrawal.status = "PROCESSING"
            withdrawal.reviewed_by = request.user
            withdrawal.reviewed_at = timezone.now()
            withdrawal.save(update_fields=["status", "reviewed_by", "reviewed_at"])

        withdrawal = send_withdrawal(pk, "Handwork Expert earnings")
        logger.info(f"Withdrawal {withdrawal.id} approved by {request.user.email}: now {withdrawal.status}")
        return response.Response(self.get_serializer(withdrawal).data)

    @action(detail=True, methods=["post"])
    def check(self, request, pk=None):
        """
        Asks Paystack what happened to a withdrawal that's still sending, for when no webhook settles it
        (an abandoned transfer, or a webhook that never arrived). Paid, failed or still sending, as Paystack says.
        """
        withdrawal = self.get_object()
        if withdrawal.status != "PROCESSING":
            return response.Response({"detail": "Only a withdrawal that's still sending can be checked."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            transfer = verify_transfer(withdrawal.reference)
        except PaystackError as error:
            return response.Response({"detail": f"Paystack: {error}"}, status=status.HTTP_400_BAD_REQUEST)

        transfer_status = (transfer or {}).get("status", "")
        with transaction.atomic():
            withdrawal = get_withdrawal_for_update(pk)
            if withdrawal.status == "PROCESSING":
                if transfer_status == "success":
                    mark_paid(withdrawal)
                elif transfer_status in TRANSFER_FAILURES:
                    mark_failed(withdrawal, TRANSFER_FAILURES[transfer_status])
                elif transfer_status == "otp" and withdrawal.note != OTP_NOTE:
                    withdrawal.note = OTP_NOTE
                    withdrawal.save(update_fields=["note"])
        logger.info(f"Withdrawal {withdrawal.id} checked by {request.user.email}: Paystack says {transfer_status}, now {withdrawal.status}")
        return response.Response(self.get_serializer(withdrawal).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        serializer = RejectWithdrawalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"]
        with transaction.atomic():
            withdrawal = get_withdrawal_for_update(pk)
            if withdrawal.status != "PENDING":
                return response.Response({"detail": "This withdrawal has already been handled."}, status=status.HTTP_400_BAD_REQUEST)
            withdrawal.reviewed_by = request.user
            withdrawal.reviewed_at = timezone.now()
            withdrawal.save(update_fields=["reviewed_by", "reviewed_at"])
            refund(withdrawal, "REJECTED", reason)
            notify(withdrawal, f"Your withdrawal of ₦{withdrawal.amount:,} wasn't approved, so it's back in your balance: {reason}")
            email_artisan(
                withdrawal, "Your withdrawal wasn't approved",
                f"Your withdrawal of ₦{withdrawal.amount:,} wasn't approved, so the money is back in your HandWorkExpert "
                f"balance.\n\nReason: {reason}\n\nIf you have any questions, please contact support.",
            )
        return response.Response(self.get_serializer(withdrawal).data)


# What a transfer's status on Paystack means for the withdrawal, when Paystack is asked directly
TRANSFER_FAILURES = {
    "failed": BANK_REFUSED,
    "reversed": BANK_REVERSED,
    "abandoned": "Paystack abandoned the transfer because no one entered the OTP in time.",
    "rejected": "Paystack didn't allow the transfer.",
    "blocked": "Paystack didn't allow the transfer.",
}
OTP_NOTE = "Paystack is waiting for an OTP. Turn off OTP for transfers in the Paystack dashboard, then finish it there."


def send_withdrawal(pk, reason):
    """
    Sends a withdrawal staff have approved (status PROCESSING) through Paystack, outside any transaction.
    A refusal puts the money back in the wallet. Returns the withdrawal as it ends up.
    """
    withdrawal = Withdrawal.objects.get(pk=pk)
    try:
        transfer = send_transfer(withdrawal.amount, withdrawal.recipient_code, withdrawal.reference, reason)
    except PaystackError as error:
        with transaction.atomic():
            withdrawal = get_withdrawal_for_update(pk)
            if withdrawal.status == "PROCESSING":
                mark_failed(withdrawal, f"Paystack: {error}")
        logger.warning(f"Transfer for withdrawal {withdrawal.id} failed to start: {error}")
        return withdrawal

    with transaction.atomic():
        withdrawal = get_withdrawal_for_update(pk)
        withdrawal.transfer_code = transfer.get("transfer_code", "")
        withdrawal.save(update_fields=["transfer_code"])
        transfer_status = transfer.get("status")
        if transfer_status == "success" and withdrawal.status == "PROCESSING":
            mark_paid(withdrawal)
        elif transfer_status == "failed" and withdrawal.status == "PROCESSING":
            mark_failed(withdrawal, BANK_REFUSED)
        elif transfer_status == "otp":
            # Stays PROCESSING: Paystack waits for an OTP, which API transfers can't give
            withdrawal.note = OTP_NOTE
            withdrawal.save(update_fields=["note"])
    return withdrawal


def get_withdrawal_for_update(pk):
    withdrawal = (Withdrawal.objects.select_for_update(of=("self",))
                  .select_related("artisan", "reviewed_by").filter(pk=pk).first())
    if withdrawal is None:
        raise Http404
    return withdrawal
