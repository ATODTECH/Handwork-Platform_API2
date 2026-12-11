import json
import os
import tempfile
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.utils import timezone

from main.tests import BookingTestCase
from services.models.job_models import AdvanceRequest, BookArtisan, Transaction, Withdrawal

COMMAND = "services.management.commands.remove_test_money"
LIVE = {"/transaction/verify/live_pay", "/transfer/verify/live_out"}


@override_settings(PAYSTACK_SECRET_KEY="sk_live_x")
class RemoveTestMoneyTests(BookingTestCase):
    """Wipes the money made with Paystack's test key, keeping live payments and withdrawals"""

    def setUp(self):
        super().setUp()
        self.backup = os.path.join(tempfile.mkdtemp(), "backup.json")
        now = timezone.now()
        earlier = now - timedelta(days=3)

        # Test money: a released job (₦9,000 earned, ₦2,000 of it advanced), an open paid job with a ₦3,000
        # advance, a ₦4,000 test withdrawal that was sent, and a ₦1,000 one that failed and came back
        released = self.booking(status="Released", agreed_amount=10000, fully_paid_at=earlier, payment_reference="test_a")
        self.earning(released, 9000, "EARNING")
        self.earning(released, 2000, "ADVANCE")
        AdvanceRequest.objects.create(booking=released, artisan=self.artisan, amount=2000, reason="x", status="RELEASED")
        self.open_test = self.booking(status="Paid", agreed_amount=10000, fully_paid_at=earlier, payment_reference="test_b")
        self.earning(self.open_test, 3000, "ADVANCE")
        AdvanceRequest.objects.create(booking=self.open_test, artisan=self.artisan, amount=3000, reason="x", status="RELEASED")
        self.withdrawal(4000, "PAID", "test_out", earlier, transfer_code="TRF_t")
        self.withdrawal(1000, "FAILED", "test_failed", earlier)

        # Live money: a released job (₦900 earned) and a ₦500 live withdrawal that was sent
        self.live = self.booking(status="Released", agreed_amount=1000, fully_paid_at=now, payment_reference="live_pay")
        self.earning(self.live, 900, "EARNING")
        self.withdrawal(500, "PAID", "live_out", now, transfer_code="TRF_l")

        # Wallet: test 9000 + 3000 - 4000 = 8000, live 900 - 500 = 400
        self.artisan.wallet_balance = Decimal("8400")
        self.artisan.save(update_fields=["wallet_balance"])

    def earning(self, booking, amount, kind):
        Transaction.objects.create(artisan=self.artisan, booking=booking, gross_amount=amount, platform_fee=0, vat=0,
                                   net_amount=amount, transaction_type=kind)

    def withdrawal(self, amount, status, reference, created, **extra):
        withdrawal = Withdrawal.objects.create(
            artisan=self.artisan, amount=amount, status=status, bank_name="UBA", account_number="0123456789",
            account_name="A", recipient_code="RCP", reference=reference, **extra)
        Withdrawal.objects.filter(pk=withdrawal.pk).update(created_at=created)

    def run_command(self, *args):
        out = StringIO()
        with mock.patch(f"{COMMAND}.paystack_has", side_effect=lambda path: path in LIVE):
            call_command("remove_test_money", *args, "--backup", self.backup, stdout=out)
        return out.getvalue()

    def test_a_dry_run_changes_nothing(self):
        output = self.run_command()
        self.assertIn("₦8,400.00 - ₦8,000.00 test money = ₦400.00", output)
        self.artisan.refresh_from_db()
        self.assertEqual(self.artisan.wallet_balance, Decimal("8400"))
        self.assertEqual(Transaction.objects.count(), 4)
        self.assertFalse(os.path.exists(self.backup))

    def test_apply_keeps_only_live_money(self):
        self.run_command("--apply")
        self.artisan.refresh_from_db()
        self.assertEqual(self.artisan.wallet_balance, Decimal("400"))
        self.assertEqual(list(Transaction.objects.values_list("booking_id", flat=True)), [self.live.id])
        self.assertFalse(AdvanceRequest.objects.exists())
        self.assertEqual(list(Withdrawal.objects.values_list("reference", flat=True)), ["live_out"])
        self.open_test.refresh_from_db()
        self.assertEqual(self.open_test.status, "Cancelled")
        self.live.refresh_from_db()
        self.assertEqual(self.live.status, "Released")
        with open(self.backup, encoding="utf-8") as file:
            backup = json.load(file)
        self.assertEqual(backup["wallets"][self.artisan.email], "8400.00")
        self.assertEqual(len(backup["transactions"]), 3)

    def test_it_stops_if_a_wallet_would_go_negative(self):
        self.artisan.wallet_balance = Decimal("100")
        self.artisan.save(update_fields=["wallet_balance"])
        with self.assertRaises(CommandError):
            self.run_command("--apply")
        self.assertEqual(Transaction.objects.count(), 4)

    @override_settings(PAYSTACK_SECRET_KEY="sk_test_x")
    def test_it_needs_the_live_key(self):
        with self.assertRaises(CommandError):
            self.run_command("--apply")
        self.assertEqual(BookArtisan.objects.filter(status="Cancelled").count(), 0)
