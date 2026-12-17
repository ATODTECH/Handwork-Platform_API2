"""
One login, two sides. An account can have a customer side ("USER"), an artisan side ("ARTISAN") or both; it has
a side once `customer_since` / `artisan_since` is set.

- `user.side` is the side in use: the access token says which, and it's only believed if the person has that side.
  Use it for "what is this person doing right now?".
- `user.has_artisan_side` / `user.has_customer_side` answer "can this person be booked / book?". Use these for
  anyone other than the signed-in user.
- `user.role` is the side last used: where signing in lands, and what tokens without a side fall back to.

DUAL_ACCOUNTS_ENABLED turns this on for everyone, DUAL_ACCOUNTS_EMAILS for test accounts only. While it's off for
someone, they have only the side they joined with; a side added earlier is kept, but out of use.
"""
from django.conf import settings
from django.db.models import F, Q

CUSTOMER, ARTISAN = "USER", "ARTISAN"
SIDES = (CUSTOMER, ARTISAN)
SIDE_LABELS = {CUSTOMER: "customer", ARTISAN: "artisan"}
SINCE_FIELDS = {CUSTOMER: "customer_since", ARTISAN: "artisan_since"}


def allowed_emails():
    return [email.strip().lower() for email in settings.DUAL_ACCOUNTS_EMAILS if email.strip()]


def dual_accounts_enabled(user):
    return settings.DUAL_ACCOUNTS_ENABLED or (user.email or "").lower() in allowed_emails()


def original_side(user):
    """The side the account was created with"""
    if user.customer_since and user.artisan_since:
        return ARTISAN if user.artisan_since < user.customer_since else CUSTOMER
    if user.artisan_since:
        return ARTISAN
    return CUSTOMER if user.customer_since else user.role


def usable_sides(user):
    """The sides this person can use now"""
    if not dual_accounts_enabled(user):
        return [original_side(user)]
    return [side for side in SIDES if getattr(user, SINCE_FIELDS[side])] or [user.role]


def addable_sides(user):
    """Sides they could add. Staff approve artisans and payouts, so a staff account can't have a second side"""
    if user.is_staff or not dual_accounts_enabled(user):
        return []
    return [side for side in SIDES if side not in usable_sides(user)]


def current_side(user):
    """The side in use: the token's, if it's one of theirs, else the one they last used"""
    sides = usable_sides(user)
    for side in (getattr(user, "_token_side", None), user.role):
        if side in sides:
            return side
    return sides[0]


def artisans_q(prefix=""):
    """Accounts whose artisan side is in use, as a filter: `User.objects.filter(artisans_q())`"""
    has_side = Q(**{f"{prefix}artisan_since__isnull": False})
    if settings.DUAL_ACCOUNTS_ENABLED:
        return has_side
    joined_as_artisan = (Q(**{f"{prefix}customer_since__isnull": True})
                         | Q(**{f"{prefix}artisan_since__lt": F(f"{prefix}customer_since")}))
    if allowed_emails():
        joined_as_artisan |= Q(**{f"{prefix}email__in": allowed_emails()})
    return has_side & joined_as_artisan


def customers_q(prefix=""):
    """Accounts with a customer side (staff aren't customers)"""
    return Q(**{f"{prefix}customer_since__isnull": False, f"{prefix}is_staff": False})


def notification_q(side):
    """This side's notifications, and those about the whole account"""
    return Q(side="") | Q(side=side)


def sides_summary(user):
    """What the website needs to show the switch"""
    from main.models import Notification

    sides = usable_sides(user)
    side = current_side(user)
    unread = Notification.objects.filter(recipient=user, is_read=False)
    return {
        "side": side,
        "sides": sides,
        "can_add": addable_sides(user),
        "unread": {other: unread.filter(side=other).count() for other in sides},
        "artisan": {
            "onboarded": user.onboardingComplete,
            "verification_status": user.verification_status,
        } if ARTISAN in sides else None,
    }
