"""
Rules for advances: part of a paid job's money an artisan asks for before the job is done (e.g. to buy
materials). The customer confirms the request is genuine, then an admin releases it. See AdvanceRequest.
"""
from decimal import Decimal

from django.db.models import Sum

from main.models import Notification
from services.models.job_models import AdvanceRequest

# An artisan can ask for an advance once the job is paid and until they mark it done
REQUEST_STATUSES = ("Paid", "In Progress")
# A request already made can be confirmed and released until the job is released, refunded or disputed
RELEASE_STATUSES = ("Paid", "In Progress", "Completed")
CENT = Decimal('0.01')


def acknowledgement_text(advance):
    """
    What the customer ticks before confirming an advance. Shown by the web as it comes from here, and stored word for
    word when they confirm, so staff can see exactly what was agreed if the job goes wrong. Change the wording here.
    """
    name = advance.artisan.first_name
    amount = Decimal(advance.amount)
    naira = f"₦{amount:,.0f}" if amount == amount.to_integral_value() else f"₦{amount:,.2f}"
    return (f"I've checked with {name} what this {naira} advance is for and that the materials are right. "
            f"I understand it will be paid to {name} before the job is done.")


def amount_paid(booking):
    """What the customer paid us for the job (the price less any referral discount)"""
    return ((booking.agreed_amount or Decimal('0')) - booking.referral_discount).quantize(CENT)


def advance_cap(booking):
    """The most that can be advanced on a job, in total"""
    return (amount_paid(booking) * AdvanceRequest.MAX_SHARE).quantize(CENT)


def advanced_total(booking, statuses=("RELEASED",), exclude=None):
    advances = AdvanceRequest.objects.filter(booking=booking, status__in=statuses)
    if exclude is not None:
        advances = advances.exclude(pk=exclude.pk)
    return advances.aggregate(total=Sum("amount"))["total"] or Decimal('0')


def advance_available(booking, exclude=None):
    """How much more can be asked for: the cap less what's released or still being asked for"""
    committed = advanced_total(booking, ("RELEASED",) + AdvanceRequest.OPEN_STATUSES, exclude=exclude)
    return max(advance_cap(booking) - committed, Decimal('0'))


def takes_advances(booking):
    """Bookings paid in full up front (not old deposit ones) with an agreed price"""
    return bool(booking.agreed_amount) and not booking.deposit_paid_at and booking.fully_paid_at is not None


def can_request_advance(booking):
    return takes_advances(booking) and booking.status in REQUEST_STATUSES


def cancel_open_advances(booking, note, notify_artisan=None):
    """Closes advance requests nobody has released yet, e.g. when a problem is reported or the job is paid out"""
    advances = list(AdvanceRequest.objects.select_for_update().filter(booking=booking, status__in=AdvanceRequest.OPEN_STATUSES))
    for advance in advances:
        advance.status = "CANCELLED"
        advance.note = note
        advance.save(update_fields=["status", "note"])
        if notify_artisan:
            Notification.objects.create(
                recipient=advance.artisan,
                message=f"Your advance request of ₦{advance.amount:,} was closed: {notify_artisan}",
                notification_type="PAYMENT",
            )
    return advances
