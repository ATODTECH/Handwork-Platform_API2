from rest_framework import serializers
from . import BookArtisan, Skill, Rating, RatingSerializers
from services.advances import acknowledgement_text
from services.models.job_models import AdvanceRequest, MaterialQuote
from django.shortcuts import get_list_or_404
from django.utils import timezone
from decimal import Decimal
# from datetime import datetime

# Paid and not yet settled: the customer and artisan see each other's phone number to arrange the job
CONTACT_STATUSES = ("Paid", "Deposit Paid", "In Progress", "Completed", "Disputed")


class ArtisanBookingSerializers(serializers.ModelSerializer):
    created_at = serializers.DateTimeField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)  # New field for combined date & time

    scheduled_date = serializers.DateField()
    scheduled_time = serializers.TimeField(format="%H:%M:%S", input_formats=["%H:%M", "%H:%M:%S"])
    
    class Meta:
        model = BookArtisan
        fields = ('id', 'artisan', 'client', 'services', 'description', 'budget', 'agreed_amount', 'created_at',
            'updated_at', 'address', 'scheduled_date', 'scheduled_time', 'status', 'completed_at',
            'fully_paid_at', 'deposit_amount', 'deposit_paid_at', 'released_at', 'cancelled_at', 'cancellation_reason',
            'disputed_at', 'dispute_reason', 'resolved_at', 'resolution_note', 'referral_discount',
        )
        # The customer is whoever is signed in, never taken from the request body; the rest move with the status
        read_only_fields = ('client', 'completed_at', 'fully_paid_at', 'deposit_amount', 'deposit_paid_at', 'released_at', 'cancelled_at', 'cancellation_reason',
                            'disputed_at', 'dispute_reason', 'resolved_at', 'resolution_note', 'referral_discount')

    def validate_scheduled_date(self, scheduled_date):
        if self.instance is None and scheduled_date < timezone.localdate():
            raise serializers.ValidationError("Choose today or a later date.")
        return scheduled_date

    def validate_artisan(self, artisan):
        # Only artisans staff have approved can take bookings
        if artisan and (not artisan.has_artisan_side or artisan.verification_status != "APPROVED" or not artisan.is_active):
            raise serializers.ValidationError("This artisan isn't available for bookings yet.")
        request = self.context.get("request")
        if artisan and request is not None and artisan.pk == request.user.pk:
            raise serializers.ValidationError("You can't book yourself.")
        return artisan

    def validate(self, attrs):
        artisan, services = attrs.get('artisan'), attrs.get('services')
        if artisan and services:
            offered = set(Skill.objects.filter(artisan=artisan).values_list('services', flat=True)) - {None}
            if offered and not {service.id for service in services} <= offered:
                raise serializers.ValidationError({"services": "This artisan doesn't offer all of these services."})
        return attrs

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['artisan'] = f"{instance.artisan.first_name} {instance.artisan.last_name}"
        representation['artisan_location'] = {"longitude": instance.artisan.longitude, 
                                      "latitude": instance.artisan.latitude, 
                                      "address": instance.artisan.address}
        representation['client'] = f"{instance.client.first_name} {instance.client.last_name}"
        representation['services'] = instance.service_names()
        representation['rating'] = self.get_artisan_rating(instance.artisan)
        representation['contact'] = self.get_contact(instance)
        # Set when the booking came from an accepted offer on a request
        # (a missing reverse one-to-one raises a subclass of AttributeError, so getattr's default covers it)
        job_request = getattr(instance, 'job_request', None)
        representation['request_id'] = job_request.id if job_request else None
        # The customer's review of this job, once they've left one
        review = getattr(instance, 'review', None)
        representation['review'] = ({"id": review.id, "star": review.star} if review and review.hidden_at is None else None)
        representation['amount_due'] = self.get_amount_due(instance)
        representation['advance'] = self.get_advance(instance)
        return representation

    def get_advance(self, booking):
        """Advances on a paid job, for its customer and artisan: the limit, what's left, and every request"""
        from services.advances import (advance_available, advance_cap, advanced_total, amount_paid,
                                       can_request_advance, takes_advances)
        request = self.context.get('request')
        if not takes_advances(booking) or request is None or request.user.pk not in (booking.client_id, booking.artisan_id):
            return None
        return {
            "paid": str(amount_paid(booking)),
            "cap": str(advance_cap(booking)),
            "released": str(advanced_total(booking)),
            "available": str(advance_available(booking)),
            "can_request": can_request_advance(booking) and not booking.advance_requests.filter(
                status__in=AdvanceRequest.OPEN_STATUSES).exists(),
            "requests": AdvanceRequestSerializer(booking.advance_requests.all(), many=True).data,
        }

    def get_amount_due(self, booking):
        """What the customer pays: the price less a referral discount (one held for it, or the next one they'd use)"""
        if not booking.agreed_amount:
            return None
        from referrals.rewards import customer_discount_preview
        request = self.context.get('request')
        if booking.status == "Accepted" and request is not None and request.user.pk == booking.client_id:
            discount = customer_discount_preview(booking)
        else:
            discount = booking.referral_discount
        return str(booking.agreed_amount - discount)

    def get_contact(self, booking):
        """The other side's phone number, once the job is paid for and they need to arrange it"""
        request = self.context.get('request')
        if booking.status not in CONTACT_STATUSES or request is None:
            return None
        if request.user == booking.client and booking.artisan:
            return booking.artisan.contact
        if request.user == booking.artisan:
            return booking.client.contact
        return None

    def get_artisan_rating(self, artisan):
        ratings = Rating.objects.filter(artisan=artisan, hidden_at__isnull=True).select_related('client', 'artisan', 'booking')
        if ratings.exists():
            return RatingSerializers(ratings, many=True).data
        return None
    
class MaterialQuoteSerializer(serializers.ModelSerializer):
    artisan = serializers.ReadOnlyField(source='artisan.get_full_name', read_only=True)
    booking_id = serializers.IntegerField(source='booking.id', read_only=True)
    status = serializers.CharField(read_only=True)
    requested_at = serializers.DateTimeField(read_only=True)

    class Meta:
        model = MaterialQuote
        fields = [
            'id', 'booking', 'booking_id', 'artisan',
            'job_title', 'material_list', 'total_cost',
            'job_description', 'requested_at', 'status',
            'admin_note'
        ]
        read_only_fields = ['status', 'requested_at', 'admin_note']

    def validate(self, data):
        request = self.context['request']
        booking = data['booking']

        # Security checks
        if booking.artisan != request.user:
            raise serializers.ValidationError("You can only request funds for your own bookings.")

        if booking.status not in ["Accepted", "Paid", "Deposit Paid", "In Progress"]:
            raise serializers.ValidationError("Material funds can only be requested after booking is accepted.")

        if data['total_cost'] <= 0:
            raise serializers.ValidationError("Total cost must be greater than zero.")

        return data

class AdvanceRequestSerializer(serializers.ModelSerializer):
    """An advance request as the customer and artisan see it"""
    sent_to_bank = serializers.SerializerMethodField()
    acknowledgement = serializers.SerializerMethodField()

    class Meta:
        model = AdvanceRequest
        fields = ('id', 'booking', 'amount', 'reason', 'status', 'note', 'created_at', 'customer_responded_at',
                  'acknowledgement', 'customer_acknowledged_at', 'released_at', 'sent_to_bank')
        read_only_fields = fields

    def get_acknowledgement(self, advance):
        """What the customer agreed to, or, while it waits for them, what they'll be asked to tick"""
        if advance.customer_acknowledgement:
            return advance.customer_acknowledgement
        return acknowledgement_text(advance) if advance.status == "PENDING" else ""

    def get_sent_to_bank(self, advance):
        """Whether the release went straight to the artisan's bank (False: it's in their wallet balance)"""
        withdrawal = advance.withdrawal
        return bool(withdrawal and withdrawal.status in ("PROCESSING", "PAID"))


class RequestAdvanceSerializer(serializers.Serializer):
    booking = serializers.IntegerField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('1'))
    reason = serializers.CharField(min_length=10, max_length=1000, trim_whitespace=True)


class ApproveAdvanceSerializer(serializers.Serializer):
    acknowledged = serializers.BooleanField(default=False)

    def validate_acknowledged(self, acknowledged):
        if not acknowledged:
            raise serializers.ValidationError("Tick the box to confirm you've checked what the advance is for.")
        return acknowledged


class DeclineAdvanceSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000, trim_whitespace=True, required=False, allow_blank=True)


class RejectAdvanceSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000, trim_whitespace=True)


class AdminAdvanceSerializer(serializers.ModelSerializer):
    """An advance request with what staff need to decide: the job, both people and the money"""
    sent_to_bank = serializers.SerializerMethodField()
    artisan = serializers.SerializerMethodField()
    client = serializers.SerializerMethodField()
    reviewed_by = serializers.SerializerMethodField()
    job = serializers.SerializerMethodField()
    withdrawal_status = serializers.SerializerMethodField()

    class Meta:
        model = AdvanceRequest
        fields = ('id', 'booking', 'amount', 'reason', 'status', 'note', 'created_at', 'customer_responded_at',
                  'customer_acknowledgement', 'customer_acknowledged_at', 'reviewed_by', 'reviewed_at', 'released_at', 'sent_to_bank', 'withdrawal_status', 'artisan',
                  'client', 'job')
        read_only_fields = fields

    get_sent_to_bank = AdvanceRequestSerializer.get_sent_to_bank

    def get_artisan(self, advance):
        return AdminBookingSerializer.person(advance.artisan)

    def get_client(self, advance):
        return AdminBookingSerializer.person(advance.booking.client)

    def get_reviewed_by(self, advance):
        reviewer = advance.reviewed_by
        return (f"{reviewer.first_name} {reviewer.last_name}".strip() or reviewer.email) if reviewer else None

    def get_withdrawal_status(self, advance):
        return advance.withdrawal.status if advance.withdrawal else None

    def get_job(self, advance):
        from services.advances import advance_available, advance_cap, advanced_total, amount_paid
        booking = advance.booking
        return {
            "id": booking.id,
            "status": booking.status,
            "services": booking.service_names(),
            "scheduled_date": booking.scheduled_date,
            "agreed_amount": str(booking.agreed_amount) if booking.agreed_amount else None,
            "paid": str(amount_paid(booking)),
            "cap": str(advance_cap(booking)),
            "released": str(advanced_total(booking)),
            "available": str(advance_available(booking, exclude=advance)),
        }


class CancelBookingSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000, trim_whitespace=True, required=False, allow_blank=True)


class ReportProblemSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=10, max_length=2000, trim_whitespace=True)


class ResolveDisputeSerializer(serializers.Serializer):
    # release pays the artisan; refund returns the customer's payment
    outcome = serializers.ChoiceField(choices=("release", "refund"))
    note = serializers.CharField(max_length=2000, trim_whitespace=True)
    # On a refund: also take back advances already released from the artisan's wallet and refund them too
    recover_advance = serializers.BooleanField(required=False, default=False)


class AdminBookingSerializer(serializers.ModelSerializer):
    """A booking with everything staff need to follow it or settle a problem"""
    client = serializers.SerializerMethodField()
    artisan = serializers.SerializerMethodField()
    services = serializers.SerializerMethodField()
    resolved_by = serializers.SerializerMethodField()

    class Meta:
        model = BookArtisan
        fields = ('id', 'client', 'artisan', 'services', 'description', 'budget', 'agreed_amount', 'address',
                  'scheduled_date', 'scheduled_time', 'status', 'created_at', 'updated_at', 'fully_paid_at',
                  'completed_at', 'released_at', 'payment_reference', 'cancelled_at', 'cancellation_reason',
                  'disputed_at', 'dispute_reason', 'resolved_at', 'resolved_by', 'resolution_note')
        read_only_fields = fields

    @staticmethod
    def person(user):
        if user is None:
            return None
        return {
            "id": str(user.id),
            "name": f"{user.first_name} {user.last_name}".strip() or user.email,
            "email": user.email,
            "contact": user.contact,
        }

    def get_client(self, booking):
        return self.person(booking.client)

    def get_artisan(self, booking):
        return self.person(booking.artisan)

    def get_services(self, booking):
        return booking.service_names()

    def get_resolved_by(self, booking):
        reviewer = booking.resolved_by
        return (f"{reviewer.first_name} {reviewer.last_name}".strip() or reviewer.email) if reviewer else None

    def to_representation(self, booking):
        from services.advances import advance_cap, advanced_total, amount_paid, takes_advances
        representation = super().to_representation(booking)
        representation['advance'] = {
            "paid": str(amount_paid(booking)),
            "cap": str(advance_cap(booking)),
            "released": str(advanced_total(booking)),
            "requests": AdvanceRequestSerializer(booking.advance_requests.all(), many=True).data,
        } if takes_advances(booking) else None
        return representation
