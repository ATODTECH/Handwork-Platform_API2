"""
The referral code typed at sign-up: either a marketer's (6 digits, added in the admin console under Settings,
Marketers) or a customer's or artisan's own Refer & earn code (7 characters). Whichever it was is kept on the account
for good. Only Refer & earn codes earn rewards: see rewards.py.
"""
from referrals.models import Marketer, ReferralCode, SignupCode

UNKNOWN_CODE = "We don't recognise this code. Check it or leave it blank."


def normalise_code(code):
    """As typed from a chat or read aloud: spaces and capitals don't matter"""
    return "".join(str(code or "").split()).upper()


def find_code_owner(code):
    """{"marketer": ...} or {"friend": ...} for a code that can be used now, or None"""
    marketer = Marketer.objects.filter(code=code, is_active=True).first()
    if marketer is not None:
        return {"marketer": marketer}
    friend = ReferralCode.objects.select_related("user").filter(code=code, user__is_active=True).first()
    return {"friend": friend.user} if friend is not None else None


def save_signup_code(user, code):
    """Keeps the (already checked) code a new account signed up with"""
    code = normalise_code(code)
    owner = find_code_owner(code) if code else None
    return SignupCode.objects.create(user=user, code=code, **owner) if owner else None
