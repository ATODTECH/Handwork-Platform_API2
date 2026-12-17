"""
Finds accounts that share an email address or phone number written differently ("John@x.com" / "john@x.com",
"0814..." / "+234814..."). Read-only by default. With --apply it rewrites every address and number in one
format, leaving the duplicates alone for support to sort out.
"""
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction

from main.contacts import normalise_contact, normalise_email
from main.models import User


class Command(BaseCommand):
    help = "List accounts sharing an email or phone number in a different format; --apply tidies the rest."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Save emails and phone numbers in one format")

    def handle(self, *args, **options):
        users = list(User.objects.order_by("date_joined"))
        changes = defaultdict(dict)
        for field, normalise in (("email", normalise_email), ("contact", normalise_contact)):
            groups = defaultdict(list)
            for user in users:
                groups[normalise(getattr(user, field))].append(user)
            duplicates = {value: group for value, group in groups.items() if len(group) > 1}
            self.stdout.write(f"\n{field}: {len(duplicates)} shared by more than one account")
            for value, group in duplicates.items():
                self.stdout.write(f"  {value}")
                for user in group:
                    self.stdout.write(f"    {user.pk}  {getattr(user, field)}  {user.role}  joined {user.date_joined:%d %b %Y}"
                                      f"{'' if user.is_active else '  (deactivated)'}")
            for value, group in groups.items():
                # A number longer than the column can't be saved; leave it as it is
                if len(group) == 1 and getattr(group[0], field) != value and len(value) <= User._meta.get_field(field).max_length:
                    changes[group[0]][field] = value
        self.stdout.write(f"\n{len(changes)} account(s) can be tidied without clashing.")
        if not options["apply"]:
            self.stdout.write("Nothing was changed. Run again with --apply to tidy them.")
            return
        with transaction.atomic():
            for user, fields in changes.items():
                User.objects.filter(pk=user.pk).update(**fields)
        self.stdout.write(self.style.SUCCESS(f"Tidied {len(changes)} account(s)."))
