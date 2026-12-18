"""
One login, two sides: see which sides an account has, add the other one, and switch between them. Adding and
switching answer with a new session, like signing in does, because the access token says which side is in use.
"""
import logging

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from main import sides
from main.emails import greeting, send_email
from main.models import Notification, OnboardingLevel, User
from main.serializers.auth_serializers import session_for

logger = logging.getLogger("main")


class SideSerializer(serializers.Serializer):
    side = serializers.ChoiceField(choices=sides.SIDES)


def refused(detail):
    return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def account_sides(request):
    """GET: this account's sides. POST {"side": "USER" | "ARTISAN"}: add that side and start using it."""
    if request.method == "GET":
        return Response(sides.sides_summary(request.user))

    serializer = SideSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    side = serializer.validated_data["side"]
    label = sides.SIDE_LABELS[side]

    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if not sides.dual_accounts_enabled(user):
            return refused("Adding a second side isn't available yet.")
        if user.is_staff:
            return refused("Staff accounts can't have a customer or artisan side.")
        if side in sides.usable_sides(user):
            return refused(f"You already have {'an' if side == sides.ARTISAN else 'a'} {label} side.")

        setattr(user, sides.SINCE_FIELDS[side], timezone.now())
        user.role = side
        changed = [sides.SINCE_FIELDS[side], "role"]
        if side == sides.ARTISAN:
            # Customers are marked as onboarded when they sign up: an artisan still has every step, then review, to go
            user.onboardingComplete = False
            user.verification_status = "PENDING"
            user.verification_note = ""
            user.verified_at = None
            user.verified_by = None
            changed += ["onboardingComplete", "verification_status", "verification_note", "verified_at", "verified_by"]
            OnboardingLevel.objects.update_or_create(
                user=user, defaults={"level_1": True, "level_2": False, "level_3": False})
        user.save(update_fields=changed)
        Notification.objects.create(
            recipient=user, notification_type="SIGNUP", side=side,
            message=("Your artisan side has been added. Finish setting it up and we'll review it." if side == sides.ARTISAN
                     else "Your customer side is ready. Post a request or find an artisan to get started."),
        )

    logger.info(f"{user.email} added a side: {label}")
    send_email(
        user.email,
        f"You added {'an artisan' if side == sides.ARTISAN else 'a customer'} side to your account",
        f"{greeting(user)}\n\nYour HandWorkExpert account now has {'an artisan' if side == sides.ARTISAN else 'a customer'} side. "
        f"You sign in with the same email and password, and switch sides from the account menu.\n\n"
        f"If you didn't do this, please change your password and contact support.\n\nThe HandWorkExpert team",
    )
    return Response(session_for(user, side), status=status.HTTP_201_CREATED)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def switch_side(request):
    """POST {"side": "USER" | "ARTISAN"}: use the other side"""
    serializer = SideSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    side = serializer.validated_data["side"]
    user = request.user
    if side not in sides.usable_sides(user):
        return Response({"detail": f"You don't have {'an artisan' if side == sides.ARTISAN else 'a customer'} side yet."},
                        status=status.HTTP_403_FORBIDDEN)
    if user.role != side:
        user.role = side
        user.save(update_fields=["role"])
    return Response(session_for(user, side))
