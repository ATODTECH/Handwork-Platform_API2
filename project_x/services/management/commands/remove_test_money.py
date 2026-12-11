"""
One-off, before launch: takes the money made with Paystack's test key out of the platform and keeps the live money.

A payment is live when Paystack can find it with the live secret key: test-mode payments and transfers
don't exist on the live side. Everything that depends on a test payment (the earning, its advances) is test
too. Withdrawals never sent to Paystack are test when they were asked for before the first live payment.

Each artisan's wallet loses exactly what test records put in it (earnings and advances, less advances taken
back and withdrawals that left the wallet), so whatever live money they have stays. Open test bookings are
closed so they can never be paid out, and test earnings, advances and withdrawals are deleted, which also
takes them out of revenue and the admin's "held" figure. The bookings themselves stay as history.

Shows what it would do unless run with --apply, and writes a JSON backup of everything it changes first.
"""
import json
from decimal import Decimal

import requests
from django.conf import settings
from django.core import serializers
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from main.models import User
from main.paystack import API_URL, TIMEOUT_SECONDS
from services.models.job_models import AdvanceRequest, BookArtisan, Transaction, Withdrawal

# Money is held from payment until the artisan is paid, so these can still be released or refunded
OPEN_STATUSES = ("Paid", "Deposit Paid", "In Progress", "Completed", "Disputed")
# A withdrawal in these took the money out of the wallet; rejected and failed ones put it back
OUT_OF_WALLET = ("PENDING", "PROCESSING", "PAID")
CLOSING_NOTE = "Closed before launch: this was a test payment, so no real money was paid or is held."


def paystack_has(path):
    """
    True when Paystack, asked with our secret key, has this payment or transfer; False when it says it doesn't.
    Anything else (Paystack down, a bad key) stops the clean-up rather than guess.
    """
    try:
        resp = requests.get(f"{API_URL}{path}", headers={"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}"},
                            timeout=TIMEOUT_SECONDS)
        body = resp.json()
    except (requests.RequestException, ValueError) as error:
        raise CommandError(f"Couldn't reach Paystack for {path}: {error}") from error
    if body.get("status"):
        return True
    if "not found" in (body.get("message") or "").lower():
        return False
    raise CommandError(f"Paystack refused {path}: {body.get('message')}")


def naira(amount):
    return f"₦{amount:,.2f}"


class Command(BaseCommand):
    help = "Removes the money made with Paystack's test key and keeps the live money. Dry run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Make the changes (otherwise it only reports them)")
        parser.add_argument("--backup", default="", help="Where to write the JSON backup (default: test_money_backup_<time>.json)")
        parser.add_argument("--allow-test-key", action="store_true", help=(
            "Run with a test secret key. Only for trying the command out: with a test key, the test payments "
            "are the ones Paystack finds, so it would keep the test money."
        ))

    def handle(self, *args, apply=False, backup="", allow_test_key=False, **options):
        if not settings.PAYSTACK_SECRET_KEY.startswith("sk_live_") and not allow_test_key:
            raise CommandError("PAYSTACK_SECRET_KEY isn't a live key (sk_live_…), so live and test payments can't be told apart.")

        # 1. Which paid bookings were paid for real
        paid = BookArtisan.objects.filter(fully_paid_at__isnull=False) | BookArtisan.objects.filter(deposit_paid_at__isnull=False) \
            | BookArtisan.objects.filter(status__in=OPEN_STATUSES + ("Released", "Refunded", "Paid in Full"))
        live_bookings, test_bookings = [], []
        for booking in paid.distinct().order_by("id"):
            reference = booking.payment_reference
            live = bool(reference) and paystack_has(f"/transaction/verify/{reference}")
            (live_bookings if live else test_bookings).append(booking)
        test_ids = {booking.id for booking in test_bookings}

        paid_times = [b.fully_paid_at or b.deposit_paid_at for b in live_bookings if b.fully_paid_at or b.deposit_paid_at]
        live_since = min(paid_times) if paid_times else timezone.now()

        # 2. Which withdrawals were real: sent and found by Paystack, or asked for after live money existed
        test_withdrawals = []
        for withdrawal in Withdrawal.objects.order_by("id"):
            if withdrawal.transfer_code or withdrawal.status in ("PROCESSING", "PAID"):
                live = paystack_has(f"/transfer/verify/{withdrawal.reference}")
            else:
                live = withdrawal.created_at >= live_since
            if not live:
                test_withdrawals.append(withdrawal)

        test_transactions = list(Transaction.objects.filter(booking_id__in=test_ids))
        test_advances = list(AdvanceRequest.objects.filter(booking_id__in=test_ids))
        unlinked = Transaction.objects.filter(booking__isnull=True).count()

        # 3. What test records put in each artisan's wallet
        test_part = {}

        def add(artisan_id, amount):
            test_part[artisan_id] = test_part.get(artisan_id, Decimal("0")) + amount

        earned_bookings = {t.booking_id for t in test_transactions if t.transaction_type == "EARNING"}
        for t in test_transactions:
            if t.transaction_type == "EARNING":
                add(t.artisan_id, t.net_amount)
            elif t.transaction_type == "ADVANCE" and t.booking_id not in earned_bookings:
                # Once a job is released its advances are part of the earning, so count them once
                add(t.artisan_id, t.net_amount)
            elif t.transaction_type == "ADVANCE_BACK":
                add(t.artisan_id, -t.net_amount)
        for w in test_withdrawals:
            if w.status in OUT_OF_WALLET:
                add(w.artisan_id, -w.amount)

        artisans = {a.id: a for a in User.objects.filter(id__in=test_part)}
        changes = []
        for artisan_id, removed in sorted(test_part.items()):
            artisan = artisans[artisan_id]
            new_balance = (artisan.wallet_balance - removed).quantize(Decimal("0.01"))
            changes.append((artisan, removed, new_balance))

        open_test = [b for b in test_bookings if b.status in OPEN_STATUSES]

        # 4. Report
        out = self.stdout.write
        out(f"Live payments: {len(live_bookings)} bookings {[b.id for b in live_bookings]}, the first paid {live_since:%d %b %Y %H:%M} UTC")
        out(f"Test payments: {len(test_bookings)} bookings {[b.id for b in test_bookings]}")
        out(f"Open test bookings to close: {[f'#{b.id} {b.status}' for b in open_test]}")
        out(f"Test records to delete: {len(test_transactions)} earnings/advance records, {len(test_advances)} advance requests, "
            f"{len(test_withdrawals)} withdrawals")
        if unlinked:
            out(self.style.WARNING(f"{unlinked} wallet records aren't linked to a booking; they're left alone."))
        out("Wallets:")
        for artisan, removed, new_balance in changes:
            out(f"  {artisan.email}: {naira(artisan.wallet_balance)} - {naira(removed)} test money = {naira(new_balance)}")
        negative = [a.email for a, _, balance in changes if balance < 0]
        if negative:
            raise CommandError(
                f"These wallets would go below zero, so live withdrawals probably paid out test money: {negative}. "
                "Nothing was changed; sort these out by hand first."
            )
        if not apply:
            out(self.style.WARNING("Dry run: nothing was changed. Run again with --apply to make these changes."))
            return

        # 5. Back up, then change everything in one go
        path = backup or f"test_money_backup_{timezone.now():%Y%m%d_%H%M%S}.json"
        snapshot = {
            "wallets": {a.email: str(a.wallet_balance) for a, _, _ in changes},
            "bookings": json.loads(serializers.serialize("json", open_test)),
            "transactions": json.loads(serializers.serialize("json", test_transactions)),
            "advances": json.loads(serializers.serialize("json", test_advances)),
            "withdrawals": json.loads(serializers.serialize("json", test_withdrawals)),
        }
        with open(path, "w", encoding="utf-8") as file:
            json.dump(snapshot, file, indent=2)
        out(f"Backup written to {path}")

        with transaction.atomic():
            for artisan, removed, _ in changes:
                locked = User.objects.select_for_update().get(pk=artisan.pk)
                locked.wallet_balance = (locked.wallet_balance - removed).quantize(Decimal("0.01"))
                locked.save(update_fields=["wallet_balance"])
            AdvanceRequest.objects.filter(id__in=[a.id for a in test_advances]).delete()
            Transaction.objects.filter(id__in=[t.id for t in test_transactions]).delete()
            Withdrawal.objects.filter(id__in=[w.id for w in test_withdrawals]).delete()
            BookArtisan.objects.filter(id__in=[b.id for b in open_test]).update(
                status="Cancelled", resolution_note=CLOSING_NOTE, resolved_at=timezone.now(),
            )
        out(self.style.SUCCESS("Done: the test money is gone and live money is untouched."))
