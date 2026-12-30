from main.contacts import contact_taken, email_taken, find_user_by_email, normalise_contact, normalise_email
from main.models import User, Skill, BankDetails, OnboardingLevel, Rating, Notification
from main.uploads import DOCUMENT_LABEL, document_type, image_type
from main.paystack import PaystackError, bank_code_for, create_recipient, resolve_account
from services.models.services_models import Services
from rest_framework import serializers
from rest_framework.validators import UniqueValidator
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.tokens import RefreshToken
from django.shortcuts import get_object_or_404, Http404
import re
import logging
import json
import ast
from django.core.validators import FileExtensionValidator
from django.utils import timezone

logger = logging.getLogger('main')


def email_taken_message(email, side, signing_up):
    """Signing up again to get the other side is the usual reason, so say how to add it when they can"""
    from main.sides import SIDE_LABELS, addable_sides
    owner = find_user_by_email(email) if signing_up else None
    if owner is not None and side in addable_sides(owner):
        return f"You already have an account. Sign in to add {'an' if side == 'ARTISAN' else 'a'} {SIDE_LABELS[side]} side."
    return "This email is already registered."


class OwnContactsMixin:
    """One account per email address and phone number, however they're written"""
    side = None

    def get_fields(self):
        fields = super().get_fields()
        # The checks below replace the exact-match ones DRF adds, which would answer first with a vaguer message
        for name in {"email", "contact"} & set(fields):
            fields[name].validators = [v for v in fields[name].validators if not isinstance(v, UniqueValidator)]
        if self.instance is None:
            # Optional, and only when signing up. The view saves it (see referrals/codes.py)
            fields["referral_code"] = serializers.CharField(write_only=True, required=False, allow_blank=True, allow_null=True)
        return fields

    def validate_referral_code(self, value):
        from referrals.codes import UNKNOWN_CODE, find_code_owner, normalise_code
        code = normalise_code(value)
        if code and find_code_owner(code) is None:
            raise serializers.ValidationError(UNKNOWN_CODE)
        return code

    def validate_email(self, value):
        if email_taken(value, exclude=self.instance):
            raise serializers.ValidationError(email_taken_message(value, self.side, signing_up=self.instance is None))
        return normalise_email(value)

    def validate_contact(self, value):
        if contact_taken(value, exclude=self.instance):
            raise serializers.ValidationError("This phone number is already registered.")
        return normalise_contact(value)


class UserSerializer(OwnContactsMixin, serializers.ModelSerializer):
    side = "USER"
    onboardingComplete = serializers.BooleanField(read_only=True)
    password = serializers.CharField(write_only=True, required=True)

    class Meta:
        model = User
        fields = ('id', 'first_name', 'last_name', 'email', 'password', 'contact',
                  'profile_image', 'gender', 'address', 'state', 'city', 'country',
                  'longitude', 'latitude', 'role', 'onboardingComplete')
        # The sign-up endpoint decides the role; it can never be changed through the API
        read_only_fields = ('role',)

    def get_fields(self):
        fields = super().get_fields()
        if self.instance is not None:
            # Profile updates can't change the password (that goes through the reset flow)
            fields.pop('password', None)
        return fields

    def validate_password(self, value):
        if len(value) <= 5:
            raise serializers.ValidationError("Password must be more than 5 characters.")
        if not re.match(r'^(?=.*\d)(?=.*[a-z])(?=.*[A-Z])(?=.*\W).+$', value):
            raise serializers.ValidationError(
                "Password must include at least one special symbol, one number, one lowercase and one uppercase letter.")
        return value

    def create(self, validated_data):
        password = validated_data.pop("password")
        instance = User.objects.create(**validated_data)
        instance.set_password(password)
        instance.save()
        return instance


class SkillSerializer(serializers.ModelSerializer):
    # The owner comes from the token, never the request
    artisan = serializers.PrimaryKeyRelatedField(read_only=True)
    services = serializers.PrimaryKeyRelatedField(
        queryset=Services.objects.all(),
        many=True,
        write_only=True,
        required=False
    )

    class Meta:
        model = Skill
        fields = (
            "id", "artisan", "services", "description", "base_charge",
            "cap_charge", "weekdays_only", "weekends_only", "weekdays_and_weekends",
            "image1", "image2", "image3"
        )

    def to_internal_value(self, data):
        # A partial update that doesn't mention services must leave them alone, not clear them
        if self.partial and 'services' not in data:
            return super().to_internal_value(data)

        services_input = data.get('services', '')
        logger.info(f"Raw services input: {services_input} (type: {type(services_input)})")

        services = []
        if services_input:
            if isinstance(services_input, list):
                services = services_input
            else:
                try:
                    services = json.loads(services_input)
                except (json.JSONDecodeError, TypeError):
                    try:
                        services = ast.literal_eval(services_input)
                    except Exception:
                        raise serializers.ValidationError(
                            {"services": "Must be a valid array of service IDs, e.g., [1, 2]"}
                        )

            if isinstance(services, (int, str)):
                services = [services]
            elif not isinstance(services, list):
                raise serializers.ValidationError({"services": "Must be an array of service IDs"})

            try:
                services = [int(s) for s in services]
            except (ValueError, TypeError):
                raise serializers.ValidationError({"services": "All service IDs must be valid integers"})

        data = data.copy()
        if not hasattr(data, 'setlist'):
            # A JSON body rather than a form
            data['services'] = services
            return super().to_internal_value(data)
        data.setlist('services', [str(s) for s in services])
        logger.info(f"Parsed services for DRF: {data.getlist('services')} (types: {[type(s) for s in data.getlist('services')]})")

        return super().to_internal_value(data)

    def validate(self, attrs):
        if self.instance is None:
            return attrs
        if 'services' in attrs:
            if not attrs['services']:
                raise serializers.ValidationError({"services": "Pick at least one service."})
            # Staff can hide a service: artisans who offer it keep it, but nobody new can pick it
            current = set(self.instance.services.values_list("id", flat=True))
            if any(not service.active and service.id not in current for service in attrs['services']):
                raise serializers.ValidationError({"services": "One of these services is no longer offered."})
        base_charge = attrs.get('base_charge', self.instance.base_charge)
        cap_charge = attrs.get('cap_charge', self.instance.cap_charge)
        if cap_charge < base_charge:
            raise serializers.ValidationError({"cap_charge": "Highest charge can't be below your lowest charge."})
        return attrs

    def create(self, validated_data):
        artisan = self.context['request'].user
        services = validated_data.pop('services')
        instance = Skill.objects.create(artisan=artisan, **validated_data)
        instance.services.set(services)
        return instance

    IMAGE_FIELDS = ("image1", "image2", "image3")

    def update(self, instance, validated_data):
        previous_names = {
            field: getattr(instance, field).name
            for field in self.IMAGE_FIELDS
            if field in validated_data and getattr(instance, field)
        }
        instance = super().update(instance, validated_data)

        # Removed photos shouldn't stay reachable at their public links
        storage = instance._meta.get_field("image1").storage
        for field, name in previous_names.items():
            if getattr(instance, field).name != name:
                try:
                    storage.delete(name)
                except Exception:
                    logger.exception(f"Couldn't delete replaced work photo {name}")

        # Same as re-uploading an ID: changes after a rejection go back to staff
        artisan = instance.artisan
        if validated_data and artisan.verification_status == "REJECTED":
            artisan.verification_status = "PENDING"
            artisan.verification_note = ""
            artisan.save(update_fields=["verification_status", "verification_note"])
        return instance

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['artisan'] = f"{instance.artisan.first_name} {instance.artisan.last_name}"
        representation['services'] = [{"id": service.id, "name": service.name} for service in instance.services.all()]
        representation['images'] = [
            {"url": instance.image1.url} if instance.image1 else None,
            {"url": instance.image2.url} if instance.image2 else None,
            {"url": instance.image3.url} if instance.image3 else None,
        ]
        representation['images'] = [img for img in representation['images'] if img is not None]
        return representation


class BankDetailSerializer(serializers.ModelSerializer):
    """
    An artisan's payout account. Saving it checks the account with Paystack: the holder's name comes
    from the bank (whatever was typed is replaced), and the account is registered for transfers.
    """
    artisan = serializers.PrimaryKeyRelatedField(read_only=True)
    # Older app builds only send the bank's name; its code is then looked up
    bank_code = serializers.CharField(max_length=10, required=False, allow_blank=True)
    account_name = serializers.CharField(max_length=350, required=False, allow_blank=True)
    verified = serializers.SerializerMethodField()

    class Meta:
        model = BankDetails
        fields = ("id", "artisan", "name", "bank_code", "account_name", "account_number", "verified",
                  "payment_on_delivery", "escrow_payment")

    def get_verified(self, bank_details):
        return bool(bank_details.recipient_code)

    def validate_account_number(self, value):
        if not re.fullmatch(r"\d{10}", value or ""):
            raise serializers.ValidationError("Account number must be exactly 10 digits.")
        return value

    def validate(self, attrs):
        current = self.instance
        name = attrs.get("name", current.name if current else "")
        account_number = attrs.get("account_number", current.account_number if current else "")
        bank_code = attrs.get("bank_code") or (current.bank_code if current and "name" not in attrs else "")
        unchanged = (current and current.recipient_code and account_number == current.account_number
                     and (not bank_code or bank_code == current.bank_code) and name == current.name)
        if unchanged:
            return attrs
        try:
            bank_code = bank_code or bank_code_for(name)
            if not bank_code:
                raise serializers.ValidationError({"name": "We don't recognise this bank. Please pick it from the list."})
            account_name = resolve_account(account_number, bank_code)
            recipient_code = create_recipient(account_name, account_number, bank_code)
        except PaystackError as error:
            raise serializers.ValidationError({"account_number": f"We couldn't verify this account: {error}"})
        attrs.update(bank_code=bank_code, account_name=account_name, recipient_code=recipient_code, verified_at=timezone.now())
        return attrs

    def create(self, validated_data):
        artisan = self.context['request'].user
        instance = BankDetails(artisan=artisan, **validated_data)
        instance.save()
        return instance


class ArtisanSerializer(OwnContactsMixin, serializers.ModelSerializer):
    """The artisan's full record: only for the artisan themselves (and staff)."""
    side = "ARTISAN"
    onboardingComplete = serializers.BooleanField(read_only=True)
    isAvailable = serializers.BooleanField(read_only=True)
    password = serializers.CharField(write_only=True, required=False)

    class Meta:
        model = User
        fields = ("id", "first_name", "last_name", "email", "contact", 'profile_image',
                  "state", "city", "nin", "bvn", "document", "address", "document_type",
                  "longitude", "latitude", "role", "onboardingComplete", "password", "isAvailable",
                  "verification_status", "verification_note")
        # The sign-up endpoint decides the role, and only staff decide verification
        read_only_fields = ("role", "verification_status", "verification_note")

    def get_fields(self):
        fields = super().get_fields()
        if self.instance is not None:
            # Profile updates can't change the password (that goes through the reset flow)
            fields.pop("password", None)
        return fields

    def validate(self, attrs):
        if self.instance is None and not attrs.get("password"):
            raise serializers.ValidationError({"password": "This field is required."})
        return attrs

    MAX_DOCUMENT_BYTES = 5 * 1024 * 1024

    def validate_document(self, document):
        if document is None:
            return document
        if not (image_type(document) or document_type(document)):
            raise serializers.ValidationError(f"Upload a JPG, PNG or WebP photo, or a {DOCUMENT_LABEL} file, of your ID.")
        if document.size > self.MAX_DOCUMENT_BYTES:
            raise serializers.ValidationError("That file is too big. The limit is 5 MB.")
        return document

    # Changing these after a rejection sends the artisan back for review
    REVIEWED_FIELDS = ("nin", "document", "document_type", "address", "state", "city")

    def update(self, instance, validated_data):
        resubmitted = instance.verification_status == "REJECTED" and any(
            field in validated_data for field in self.REVIEWED_FIELDS
        )
        instance = super().update(instance, validated_data)
        if resubmitted:
            instance.verification_status = "PENDING"
            instance.verification_note = ""
            instance.save(update_fields=["verification_status", "verification_note"])
        return instance

    def create(self, validated_data):
        password = validated_data.pop("password", None)
        if password:
            if not re.match(r'^(?=.*\d)(?=.*[a-z])(?=.*[A-Z])(?=.*\W).+$', password):
                raise serializers.ValidationError(
                    {"error": "Passwords must include at least one special symbol, one number, one lowercase letter, and one uppercase letter."})

        instance = User.objects.create(**validated_data)
        if password:
            instance.set_password(password)
            instance.save()
        return instance

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        # This is their artisan profile, whichever side they happen to be using
        representation['role'] = "ARTISAN"
        representation['skill'] = self.get_artisan_skill(instance)
        representation['rating'] = self.get_artisan_rating(instance)
        representation['review_summary'] = review_summary(instance)
        return representation

    def get_artisan_skill(self, artisan):
        skill = Skill.objects.filter(artisan=artisan).select_related('artisan').first()
        if skill is None:
            return None
        return SkillSerializer(skill).data

    def get_artisan_rating(self, artisan):
        # The latest review (mobile shows one)
        rating = visible_reviews().filter(artisan=artisan).select_related('artisan', 'client', 'booking').first()
        if rating is None:
            return None
        return RatingSerializers(rating).data


class PublicArtisanSerializer(ArtisanSerializer):
    """What anyone browsing artisans may see: no contact details, ID numbers, documents or address."""

    class Meta(ArtisanSerializer.Meta):
        fields = ("id", "first_name", "last_name", "profile_image", "state", "city",
                  "longitude", "latitude", "role", "isAvailable")
        read_only_fields = fields

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        # Coordinates come from the phone at sign-up and may be someone's home: only share the rough area
        for field in ("longitude", "latitude"):
            representation[field] = self.rough_coordinate(representation[field])
        return representation

    @staticmethod
    def rough_coordinate(value):
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            return None


class OnboardingLevelSerializer(serializers.ModelSerializer):
    class Meta:
        model = OnboardingLevel
        fields = ("level_1", "level_2", "level_3")


def get_user_onboarding_level(user):
    onboarding = OnboardingLevel.objects.filter(user=user).first()
    return OnboardingLevelSerializer(onboarding).data if onboarding else []


def session_for(user, side=None):
    """
    A signed-in session on one side of the account: the tokens, which carry the side, and what the apps need
    to open the right dashboard. Without a side, the one last used.
    """
    from main.sides import CUSTOMER, addable_sides, usable_sides
    side = side or user.side
    refresh = MyTokenObtainPairSerializer.get_token(user)
    # The access token copies it, and so does every token refreshed from this one
    refresh["side"] = side
    return {
        "id": user.id,
        "refresh": str(refresh),
        "access": str(refresh.access_token),
        "name": f"{user.first_name} {user.last_name}",
        "role": side,
        "sides": usable_sides(user),
        "can_add": addable_sides(user),
        "is_staff": user.is_staff,
        "longitude": user.longitude,
        "latitude": user.latitude,
        # Only artisans have onboarding to finish
        "onboardingComplete": side == CUSTOMER or user.onboardingComplete,
        "onboarding_level": get_user_onboarding_level(user),
    }


class MyTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token['email'] = user.email
        return token

    def validate(self, attrs):
        # Checks the password, refuses deactivated accounts and records the sign-in
        super().validate(attrs)
        return session_for(self.user)


# Bookings a customer can review: released to the artisan (old deposit bookings end at "Paid in Full")
REVIEWABLE_STATUSES = ("Released", "Paid in Full")
# The customer can change their review for this long, and until the artisan replies
REVIEW_EDIT_DAYS = 14


def visible_reviews():
    return Rating.objects.filter(hidden_at__isnull=True)


def review_summary(artisan):
    """Average and count of an artisan's verified reviews (those tied to a job), which staff haven't hidden"""
    from django.db.models import Avg, Count
    totals = visible_reviews().filter(artisan=artisan, booking__isnull=False).aggregate(
        average=Avg("star"), count=Count("id")
    )
    return {"average": round(totals["average"], 1) if totals["average"] else None, "count": totals["count"]}


class RatingSerializers(serializers.ModelSerializer):
    """
    A review of an artisan, left by the customer after a released booking. The customer writes star,
    message and (when creating) booking; the artisan comes from the booking, and replies separately.
    """
    verified = serializers.SerializerMethodField()
    services = serializers.SerializerMethodField()

    class Meta:
        model = Rating
        fields = ("id", "client", "artisan", "booking", "star", "message", "reply", "replied_at", "verified",
                  "services", "created_at", "updated_at")
        # The author is the signed-in customer and the artisan comes from the booking, never the request body
        read_only_fields = ("client", "artisan", "reply", "replied_at", "created_at", "updated_at")
        extra_kwargs = {"booking": {"required": True, "allow_null": False}}

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        # First name and initial: enough to show it's a real person, without their full name
        client = instance.client
        representation['client'] = f"{client.first_name} {client.last_name[:1]}.".strip() if client.last_name else client.first_name
        representation['artisan'] = f"{instance.artisan.first_name} {instance.artisan.last_name}"
        return representation

    def get_verified(self, rating):
        return rating.booking_id is not None

    def get_services(self, rating):
        booking = rating.booking
        return booking.service_names() if booking else []

    def validate_message(self, message):
        message = message.strip()
        if len(message) > 2000:
            raise serializers.ValidationError("Keep your review under 2,000 characters.")
        return message

    def validate_booking(self, booking):
        if self.instance is not None:
            if booking != self.instance.booking:
                raise serializers.ValidationError("A review stays with its job.")
            return booking
        request = self.context["request"]
        if booking.client_id != request.user.pk:
            raise serializers.ValidationError("You can only review your own jobs.")
        if booking.status not in REVIEWABLE_STATUSES or booking.artisan_id is None:
            raise serializers.ValidationError("You can review a job once it's done and the artisan has been paid.")
        if booking.artisan_id == request.user.pk:
            raise serializers.ValidationError("You can't review yourself.")
        if Rating.objects.filter(booking=booking).exists():
            raise serializers.ValidationError("You've already reviewed this job.")
        return booking


class ReviewReplySerializer(serializers.Serializer):
    reply = serializers.CharField(min_length=2, max_length=1000, trim_whitespace=True)


class NotificationSerializer(serializers.ModelSerializer):
    recipient = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())

    class Meta:
        model = Notification
        fields = ('id', 'recipient', 'message', 'notification_type', 'created_at', 'is_read')

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['recipient'] = f"{instance.recipient.first_name} {instance.recipient.last_name}"
        return representation

# from main.models import User, Skill, BankDetails, OnboardingLevel, Rating, Notification
# from services.models.services_models import Services
# from rest_framework import serializers
# from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
# from rest_framework_simplejwt.views import TokenObtainPairView
# from rest_framework_simplejwt.tokens import RefreshToken
# from django.shortcuts import get_object_or_404, Http404
# import re
# import logging
# import json
# import ast
# import cloudinary.uploader
# from django.core.validators import FileExtensionValidator

# logger = logging.getLogger('main')


# class UserSerializer(serializers.ModelSerializer):
#     onboardingComplete = serializers.BooleanField(read_only=True)
    
#     class Meta:
#         model = User
#         fields = ('id', 'first_name', 'last_name', 'email', 'contact', 'profile_image', 'gender', 'address', 'state', 'city', 'country', 'longitude', 'latitude', 'role', 'onboardingComplete')
#         fields = ('id', 'first_name', 'last_name', 'email', 'password', 'contact', 'profile_image', 'gender', 'address', 'state', 'city', 'country', 'longitude', 'latitude', 'role', 'onboardingComplete')
#         extra_kwargs = {
#             'password': {'write_only': True},   
#         }
        
#     def validate(self, attrs):
#         password = attrs.get("password")
#         email = attrs.get("email")

#         if password:
#             # Validate the password using regular expressions
#             if not re.match(r'^(?=.*\d)(?=.*[a-z])(?=.*[A-Z])(?=.*\W).+$', password):
#                 raise serializers.ValidationError(
#                     {"error": "Passwords must include at least one special symbol, one number, one lowercase letter, and one uppercase letter."})
#             if len(password) <= 5:
#                 raise serializers.ValidationError("Passwords must be more than 5 characters.")
            
#             # Validate Email
#             if User.objects.filter(email=email).exists():
#                 raise serializers.ValidationError({"error": "Sorry this email is taken!"})
#         return attrs
    
#     def validate_email(self, value):
#         """
#         Check that the email is unique.
#         """
#         if User.objects.filter(email=value).exists():
#             raise serializers.ValidationError("This email is already registered.")
#         return value

#     def create(self, validated_data):
#         # Extract password from validated_data
#         password = validated_data.pop("password", None)

#         instance = User.objects.create(**validated_data)
#         if password:
#             # Set and save the user's password only if a valid password is provided
#             instance.set_password(password)
#             instance.save()
#         return instance

# class SkillSerializer(serializers.ModelSerializer):
#     artisan =serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), required=False)
#     services = serializers.PrimaryKeyRelatedField(
#         queryset=Services.objects.all(),
#         many=True,
#         write_only=True,
#         required=False
#     )
#     class Meta:
#         model = Skill
#         fields = (
#             "id", "artisan", "services", "description", "base_charge", 
#             "cap_charge", "weekdays_only", "weekends_only", "weekdays_and_weekends",
#             "image1", "image2", "image3"
#         )
    
#     def to_internal_value(self, data):
#         services_input = data.get('services', '')
#         logger.info(f"Raw services input: {services_input} (type: {type(services_input)})")

#         services = []
#         if services_input:
#             if isinstance(services_input, list):
#                 services = services_input
#             else:
#                 try:
#                     services = json.loads(services_input)
#                 except (json.JSONDecodeError, TypeError):
#                     try:
#                         services = ast.literal_eval(services_input)
#                     except Exception:
#                         raise serializers.ValidationError(
#                             {"services": "Must be a valid array of service IDs, e.g., [1, 2]"}
#                         )

#             # Normalize to a flat list of ints
#             if isinstance(services, (int, str)):
#                 services = [services]
#             elif not isinstance(services, list):
#                 raise serializers.ValidationError({"services": "Must be an array of service IDs"})

#             try:
#                 services = [int(s) for s in services]
#             except (ValueError, TypeError):
#                 raise serializers.ValidationError({"services": "All service IDs must be valid integers"})

#         # 🟢 Convert each item to a string so DRF parses it correctly as pk values
#         data = data.copy()
#         data.setlist('services', [str(s) for s in services])  # important
#         logger.info(f"Parsed services for DRF: {data.getlist('services')} (types: {[type(s) for s in data.getlist('services')]})")

#         return super().to_internal_value(data)
    
#     def create(self, validated_data):
#         # Set the artisan to the current user from the request
#         artisan = self.context['request'].user

#         # Extract services from validate_Data since it cannot be assigned directly
#         services = validated_data.pop('services')
        
#         # Create the Skill instance without services
#         instance = Skill.objects.create(artisan=artisan, **validated_data)
        
#         # Set the many-to-many field for services
#         instance.services.set(services)

#         return instance
    
#     def to_representation(self, instance):
#        representation = super().to_representation(instance)
#        representation['artisan'] = f"{instance.artisan.first_name} {instance.artisan.last_name}"
#        representation['services'] = [{"id": service.id, "name": service.name} for service in instance.services.all()]
#        representation['images'] = [
#            {"url": instance.image1.url} if instance.image1 else None,
#            {"url": instance.image2.url} if instance.image2 else None,
#            {"url": instance.image3.url} if instance.image3 else None,
#        ]
#        # Filter out None values for cleaner output
#        representation['images'] = [img for img in representation['images'] if img is not None]
#        return representation

# class BankDetailSerializer(serializers.ModelSerializer):
#     artisan =serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), required=False)
#     class Meta:
#         model = BankDetails
#         fields = ("id", "artisan", "name", "account_name", "account_number", "payment_on_delivery", "escrow_payment")
    
#     def create(self, validated_data):
#         artisan = self.context['request'].user
#         instance = BankDetails(artisan=artisan, **validated_data)
#         instance.save()
#         return instance


# class ArtisanSerializer(serializers.ModelSerializer):
#     onboardingComplete = serializers.BooleanField(read_only=True)
#     isAvailable = serializers.BooleanField(read_only=True)
#     class Meta:
#         model = User
#         fields = ("id", "first_name", "last_name", "email", "contact", 'profile_image', "state", "city", "nin", "bvn", "document", "address", "document_type", "longitude", "latitude", "role", "onboardingComplete", "password", "isAvailable")
        
#     extra_kwargs = {
#             'nin': {'required': False},
#             'profile_image': {'required': False},
#             'bvn': {'required': False},
#             'document': {'required': False},
#             'document_type': {'required': False},
#             'role': {'required': False},
#             'state': {'required': False},
#             'onboardingComplete': {'required': False},
#             'isAvailable': {'required': False}
#         }
    
#     def validate(self, attrs):
#         email = attrs.get("email")
#         if User.objects.filter(email=email).exists():
#                 raise serializers.ValidationError({"error": "Sorry this email is taken!"})
#         return attrs

#     def create(self, validated_data):
#         # Extract password from validated_data
#         password = validated_data.pop("password", None)
#         if password:
#             # Validate the password using regular expressions
#             if not re.match(r'^(?=.*\d)(?=.*[a-z])(?=.*[A-Z])(?=.*\W).+$', password):
#                 raise serializers.ValidationError(
#                     {"error": "Passwords must include at least one special symbol, one number, one lowercase letter, and one uppercase letter."})

#         instance = User.objects.create(**validated_data)
#         if password:
#             # Set and save the user's password only if a valid password is provided
#             instance.set_password(password)
#             instance.save()
#         return instance
    
#     def to_representation(self, instance):
#         representation = super().to_representation(instance)
#         representation['skill'] = self.get_artisan_skill(instance)
#         representation['rating'] = self.get_artisan_rating(instance)
        representation['review_summary'] = review_summary(instance)
#         return representation
    
#     def get_artisan_skill(self, artisan):
#         # Try to get the Skill instance
#         skill = Skill.objects.filter(artisan=artisan).select_related('artisan').first()
        
#         # If no skill found, return None
#         if skill is None:
#             return None
        
#         # Otherwise, return the serialized skill data
#         return SkillSerializer(skill).data
    
#     def get_artisan_rating(self, artisan):
#         rating = Rating.objects.filter(artisan=artisan).select_related('artisan', 'client').first()

#         if rating is None:
#             return None
        
#         return RatingSerializers(rating).data
        

# class OnboardingLevelSerializer(serializers.ModelSerializer):
#     class Meta:
#         model = OnboardingLevel
#         fields = ("level_1", "level_2", "level_3")


# class MyTokenObtainPairSerializer(TokenObtainPairSerializer):
#     @classmethod
#     def get_token(cls, user):
#         # Obtain the original token from the superclass
#         token = super().get_token(user)

#         # Add custom claims to the token
#         token['email'] = user.email
#         return token
    
#     def validate(self, attrs):
#         # Validate the incoming data using the superclass method
#         data = super().validate(attrs)
        
#         # Get the user's ID and generate the refresh token
#         user_id = self.user.id
#         refresh = self.get_token(self.user)

#         onboarding_data = self.get_user_onboarding_level(self.user)
        
#         # Add custom data to the response
#         data.update({
#             "id": user_id,
#             "refresh": str(refresh),
#             "access": str(refresh.access_token),
#             "name": f"{self.user.first_name} {self.user.last_name}",
#             "role": self.user.role,
#             "longitude": self.user.longitude,
#             "latitude": self.user.latitude,
#             "onboardingComplete": self.user.onboardingComplete,
#             "onboarding_level": onboarding_data
#         })
        
#         return data
    
#     def get_user_onboarding_level(self, user):
#         try:
#             onboarding = OnboardingLevel.objects.get(user=user)
#         except OnboardingLevel.DoesNotExist:
#             return []
#         return OnboardingLevelSerializer(onboarding).data
    

# class RatingSerializers(serializers.ModelSerializer):
#     class Meta:
#         model = Rating
#         fields = ("id", "client", "artisan", "star", "message")
    
#     def to_representation(self, instance):
#         representation = super().to_representation(instance)
#         representation['client'] = f"{instance.client.first_name} {instance.client.last_name}"
#         representation['artisan'] = f"{instance.artisan.first_name} {instance.artisan.last_name}"
#         return representation
    
# class NotificationSerializer(serializers.ModelSerializer):
#     recipient = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    
#     class Meta:
#         model = Notification
#         fields = ('id', 'recipient', 'message', 'notification_type', 'created_at', 'is_read')
    
#     def to_representation(self, instance):
#         representation = super().to_representation(instance)
#         representation['recipient'] = f"{instance.recipient.first_name} {instance.recipient.last_name}"
#         return representation