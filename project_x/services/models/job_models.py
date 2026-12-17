from django.db import models
from . import User, Services
from decimal import Decimal
from django.utils import timezone

class AutoDateTimeField(models.DateTimeField):
    def pre_save(self, model_instance, add):
        return timezone.now()

class BookArtisan(models.Model):
    # Pending -> Accepted (artisan sets the price) -> Paid (customer pays it all; we hold it)
    # -> In Progress -> Completed (artisan) -> Released (customer confirms; artisan is credited).
    # The customer can cancel before paying (Cancelled), and report a problem once paid (Disputed), which
    # staff settle by paying the artisan (Released) or refunding the customer (Refunded).
    # "Deposit Paid" and "Paid in Full" belong to the old 70% deposit + 30% balance flow.
    STATUS = (
        ("Pending", "Pending"),
        ("Accepted", "Accepted"),
        ("Declined", "Declined"),
        ("Cancelled", "Cancelled"),
        ("Disputed", "Disputed"),
        ("Refunded", "Refunded"),
        ("Paid", "Paid"),
        ("Deposit Paid", "Deposit Paid"),
        ("In Progress", "In Progress"),
        ("Completed", "Completed"),
        ("Released", "Released"),
        ("Paid in Full", "Paid in Full"),
    )
    client = models.ForeignKey(User, on_delete=models.DO_NOTHING, limit_choices_to={'customer_since__isnull': False},related_name='job_owner')
    artisan = models.ForeignKey(User, on_delete=models.DO_NOTHING, limit_choices_to={'artisan_since__isnull': False}, null=True)
    services = models.ManyToManyField(Services, related_name="booked_service")
    # From a request for a service we don't list yet ("Pool cleaning"); shown in place of the services
    custom_service = models.CharField(max_length=80, blank=True, default="")
    description = models.TextField()
    budget = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    agreed_amount = models.DecimalField(
        max_digits=12, 
        decimal_places=2, 
        null=True, 
        blank=True,
        help_text="Final agreed price set by artisan when accepting the booking"
    )
    deposit_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Amount paid as deposit (e.g., 70%)"
    )
    deposit_paid_at = models.DateTimeField(null=True, blank=True)
    balance_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Remaining amount after deposit"
    )
    fully_paid_at = models.DateTimeField(null=True, blank=True)
    # A referral reward's 5% off, taken off what the customer pays; we absorb it and the artisan is paid in full
    referral_discount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    # When the artisan marked the job done; it's released automatically a while after this
    completed_at = models.DateTimeField(null=True, blank=True)
    # When the artisan's earnings were added to their wallet
    released_at = models.DateTimeField(null=True, blank=True)
    # The Paystack reference of the full payment, needed to refund it
    payment_reference = models.CharField(max_length=100, blank=True, default="")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True, default="")
    # A problem the customer reported; it holds the payment until staff settle it
    disputed_at = models.DateTimeField(null=True, blank=True)
    dispute_reason = models.TextField(blank=True, default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='resolved_bookings')
    resolution_note = models.TextField(blank=True, default="")
    address =models.CharField(max_length=400, null=True)
    scheduled_date = models.DateField(null=True)
    scheduled_time = models.TimeField(null=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = AutoDateTimeField()
    status = models.CharField(max_length=30, default="Pending")

    def __str__(self):
        return self.status

    def service_names(self):
        """What the job is for: its services, or the unlisted service the customer typed"""
        names = [service.name for service in self.services.all()]
        return names or ([self.custom_service] if self.custom_service else [])
    
    DEPOSIT_PERCENTAGE = Decimal('70')

    class Meta:
        constraints = [
            # One account can have both sides, but nobody books themselves
            models.CheckConstraint(check=~models.Q(client=models.F('artisan')), name='booking_is_not_with_yourself'),
        ]

    def save(self, *args, **kwargs):
        if self.agreed_amount and self.agreed_amount > 0:
            percentage = self.DEPOSIT_PERCENTAGE / Decimal('100')
            self.deposit_amount = (self.agreed_amount * percentage).quantize(Decimal('0.01'))
            self.balance_amount = (self.agreed_amount - self.deposit_amount).quantize(Decimal('0.01'))
        super().save(*args, **kwargs)

class MaterialQuote(models.Model):
    booking = models.ForeignKey(
        BookArtisan,
        on_delete=models.CASCADE,
        related_name='material_quotes'
    )
    artisan = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        limit_choices_to={'artisan_since__isnull': False},
        related_name='material_quotes'
    )
    job_title = models.CharField(max_length=255)
    material_list = models.CharField(max_length=255)  # e.g. "Plywood, Nails, Paint"
    total_cost = models.DecimalField(max_digits=12, decimal_places=2)
    job_description = models.TextField()
    requested_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(
        max_length=20,
        choices=[
            ('Pending', 'Pending'),
            ('Approved', 'Approved'),
            ('Rejected', 'Rejected'),
        ],
        default='Pending'
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    admin_note = models.TextField(blank=True, null=True) # Note from admin on approval/rejection

    class Meta:
        verbose_name = "Material Quote Request"
        verbose_name_plural = "Material Quote Requests"
        ordering = ['-requested_at']

    def __str__(self):
        return f"Material Quote #{self.id} - {self.job_title} by {self.artisan.get_full_name()}"
    
class Transaction(models.Model):
    artisan = models.ForeignKey(User, on_delete=models.CASCADE, related_name='transactions')
    booking = models.ForeignKey(BookArtisan, on_delete=models.SET_NULL, null=True)
    gross_amount = models.DecimalField(max_digits=12, decimal_places=2)
    platform_fee = models.DecimalField(max_digits=12, decimal_places=2)
    vat = models.DecimalField(max_digits=12, decimal_places=2)
    net_amount = models.DecimalField(max_digits=12, decimal_places=2)
    transaction_type = models.CharField(max_length=20)  # 'EARNING', 'WITHDRAWAL'
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.artisan.email} - ₦{self.net_amount} ({self.transaction_type})"


class Withdrawal(models.Model):
    """
    An artisan moving money from their wallet to their bank. The amount leaves the wallet when they ask;
    staff approve it, Paystack sends it, and a failure or rejection puts it back.
    """
    STATUS = (
        ("PENDING", "Waiting for staff"),
        ("PROCESSING", "Sent to Paystack"),
        ("PAID", "Paid"),
        ("FAILED", "Failed"),
        ("REJECTED", "Rejected"),
    )
    artisan = models.ForeignKey(User, on_delete=models.PROTECT, related_name='withdrawals')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=12, choices=STATUS, default="PENDING")
    # The account it goes to, as it was when requested
    bank_name = models.CharField(max_length=100)
    account_number = models.CharField(max_length=10)
    account_name = models.CharField(max_length=350)
    recipient_code = models.CharField(max_length=50)
    # Our reference for the Paystack transfer, and Paystack's own code for it
    reference = models.CharField(max_length=50, unique=True)
    transfer_code = models.CharField(max_length=50, blank=True, default="")
    # Why it was rejected or failed
    note = models.TextField(blank=True, default="")
    reviewed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.artisan.email} - ₦{self.amount} ({self.status})"



class AdvanceRequest(models.Model):
    """
    An artisan asking for part of a paid job's money before it's done, e.g. to buy materials. The customer
    confirms it's genuine, then an admin releases it: it's added to the artisan's wallet and, when their bank
    account is verified, sent straight to it. Advances are taken off what the artisan is paid when the job is
    released. Together they can't be more than MAX_SHARE of what the customer paid.

        PENDING (customer to confirm) -> APPROVED (staff to release) -> RELEASED
        -> DECLINED (by the customer) / REJECTED (by staff) / CANCELLED (artisan withdrew it, or the job moved on)
    """
    MAX_SHARE = Decimal('0.50')
    STATUS = (
        ("PENDING", "Waiting for the customer"),
        ("APPROVED", "Waiting for staff"),
        ("RELEASED", "Released"),
        ("DECLINED", "Declined by the customer"),
        ("REJECTED", "Rejected by staff"),
        ("CANCELLED", "Cancelled"),
    )
    OPEN_STATUSES = ("PENDING", "APPROVED")

    booking = models.ForeignKey(BookArtisan, on_delete=models.PROTECT, related_name='advance_requests')
    artisan = models.ForeignKey(User, on_delete=models.PROTECT, related_name='advance_requests')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    # What the money is for, in the artisan's words
    reason = models.TextField()
    status = models.CharField(max_length=10, choices=STATUS, default="PENDING")
    customer_responded_at = models.DateTimeField(null=True, blank=True)
    # When confirming, the customer ticks that they've checked what the money is for (see acknowledgement_text).
    # The words they agreed to are kept as they were, as evidence if the job goes wrong
    customer_acknowledgement = models.TextField(blank=True, default="")
    customer_acknowledged_at = models.DateTimeField(null=True, blank=True)
    # Why the customer declined, why staff rejected it, or why it was cancelled
    note = models.TextField(blank=True, default="")
    reviewed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    released_at = models.DateTimeField(null=True, blank=True)
    # The transfer that sent it to the artisan's bank, if one was made
    withdrawal = models.OneToOneField(Withdrawal, on_delete=models.SET_NULL, null=True, blank=True, related_name='advance')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Advance #{self.id} - ₦{self.amount} for booking {self.booking_id} ({self.status})"
