"""
One spelling for each email address and phone number, so the same person can't register twice by writing
them differently ("John@x.com" / "john@x.com", "0814..." / "+234814...").
"""
import re


def normalise_email(email):
    return (email or "").strip().lower()


def normalise_contact(contact):
    """
    A phone number in international format. A number without a country code is taken as Nigerian; anything that
    doesn't look like one only loses its spaces and punctuation.
    """
    raw = (contact or "").strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return raw
    if raw.startswith("00"):
        digits = digits[2:]
        raw = "+"
    # +234 0814... is a common slip: the 0 is dropped after a country code
    if digits.startswith("2340") and len(digits) == 14:
        digits = "234" + digits[4:]
    if raw.startswith("+"):
        return f"+{digits}"
    if len(digits) == 11 and digits.startswith("0"):
        return f"+234{digits[1:]}"
    if len(digits) == 13 and digits.startswith("234"):
        return f"+{digits}"
    if len(digits) == 10 and digits[0] in "789":
        return f"+234{digits}"
    return digits


def contact_variants(contact):
    """Every way this number may already be stored (numbers saved before they were normalised)"""
    number = normalise_contact(contact)
    variants = {(contact or "").strip(), number}
    if number.startswith("+234"):
        local = number[4:]
        variants |= {f"0{local}", f"234{local}", local, f"+2340{local}"}
    elif number.startswith("+"):
        variants.add(number[1:])
    return variants - {""}


def email_taken(email, exclude=None):
    from main.models import User
    others = User.objects.filter(email__iexact=normalise_email(email))
    return (others.exclude(pk=exclude.pk) if exclude is not None else others).exists()


def contact_taken(contact, exclude=None):
    from main.models import User
    others = User.objects.filter(contact__in=contact_variants(contact))
    return (others.exclude(pk=exclude.pk) if exclude is not None else others).exists()


def find_user_by_email(email):
    """The account for this address, whatever its capitals. Two old accounts differing only by capitals need the exact one."""
    from main.models import User
    email = (email or "").strip()
    exact = User.objects.filter(email=email).first()
    if exact is not None:
        return exact
    matches = list(User.objects.filter(email__iexact=email)[:2])
    return matches[0] if len(matches) == 1 else None
