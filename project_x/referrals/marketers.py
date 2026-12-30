"""
/api/admin/marketers: the field marketers and their sign-up codes. Any staff member can see the list; only admins can
add, edit, deactivate or reactivate. Codes are generated, never edited and never reused.
"""
import logging

from django.db.models import Count
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response

from main.contacts import normalise_contact
from main.permissions import IsStaffAdmin
from referrals.models import Marketer

logger = logging.getLogger("main")

MAX_AREAS = 30


class MarketerSerializer(serializers.ModelSerializer):
    areas = serializers.ListField(
        child=serializers.CharField(max_length=60, trim_whitespace=True), max_length=MAX_AREAS,
        error_messages={"max_length": f"Choose up to {MAX_AREAS} areas."},
    )
    signups = serializers.SerializerMethodField()

    class Meta:
        model = Marketer
        fields = ("id", "name", "phone", "state", "areas", "code", "is_active", "signups", "created_at")
        read_only_fields = ("code", "is_active", "created_at")
        # validate_phone checks this after writing the number one way
        extra_kwargs = {"phone": {"validators": []}, "state": {"required": True}}

    def get_signups(self, marketer):
        # Annotated by the view; a marketer just added has none
        return getattr(marketer, "signup_count", 0)

    def validate_phone(self, value):
        phone = normalise_contact(value)
        digits = phone.lstrip("+")
        if not (digits.isdigit() and 7 <= len(digits) <= 14):
            raise serializers.ValidationError("Enter a valid phone number.")
        others = Marketer.objects.filter(phone=phone)
        if self.instance is not None:
            others = others.exclude(pk=self.instance.pk)
        taken = others.first()
        if taken is not None:
            raise serializers.ValidationError(f"{taken.name} already has this phone number. Their code is {taken.code}.")
        return phone

    def validate_areas(self, areas):
        # "Yaba" and "yaba" are one area
        unique = {}
        for area in areas:
            unique.setdefault(area.casefold(), area)
        if not unique:
            raise serializers.ValidationError("Choose at least one area.")
        return list(unique.values())


class AdminMarketerViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    serializer_class = MarketerSerializer
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_permissions(self):
        return [IsAdminUser()] if self.action == "list" else [IsStaffAdmin()]

    def get_queryset(self):
        return Marketer.objects.annotate(signup_count=Count("signups")).order_by("-is_active", "name", "id")

    def perform_create(self, serializer):
        marketer = serializer.save(added_by=self.request.user)
        logger.info(f"Marketer {marketer.name} ({marketer.code}) added by {self.request.user.email}")

    def perform_update(self, serializer):
        marketer = serializer.save()
        logger.info(f"Marketer {marketer.name} ({marketer.code}) edited by {self.request.user.email}")

    def set_active(self, request, is_active):
        marketer = self.get_object()
        if marketer.is_active == is_active:
            return Response({"detail": f"This marketer is already {'active' if is_active else 'deactivated'}."},
                            status=status.HTTP_400_BAD_REQUEST)
        marketer.is_active = is_active
        marketer.save(update_fields=["is_active"])
        logger.info(f"Marketer {marketer.name} ({marketer.code}) {'re' if is_active else 'de'}activated by {request.user.email}")
        return Response(self.get_serializer(marketer).data)

    @action(detail=True, methods=["post"])
    def deactivate(self, request, pk=None):
        """Their code stops working for new sign-ups; past ones stay theirs"""
        return self.set_active(request, False)

    @action(detail=True, methods=["post"])
    def reactivate(self, request, pk=None):
        return self.set_active(request, True)
