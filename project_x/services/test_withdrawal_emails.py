from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import override_settings

from main.models import Notification
from main.paystack import PaystackError
from main.tests import ApiTestCase, make_user
from services.models.job_models import Withdrawal
from services.views.payouts import record_transfer


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", EMAIL_IN_BACKGROUND=False)
class WithdrawalEmailTests(ApiTestCase):
    def setUp(self):
        self.admin = make_user("boss@example.com", is_staff=True, is_superuser=True)
        self.artisan = make_user("ade@example.com", role="ARTISAN")

    def withdrawal(self, status="PROCESSING"):
        return Withdrawal.objects.create(artisan=self.artisan, amount=Decimal("5000"), bank_name="GTBank", status=status,
                                         account_number="0123456789", account_name="Ade", recipient_code="R", reference="w1")

    def balance(self):
        self.artisan.refresh_from_db()
        return self.artisan.wallet_balance

    def the_email(self):
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["ade@example.com"])
        return mail.outbox[0]

    def test_sent_is_emailed_once_and_only_after_saving(self):
        self.withdrawal()
        with self.captureOnCommitCallbacks(execute=True):
            record_transfer("transfer.success", {"reference": "w1"})
            self.assertEqual(mail.outbox, [])
        # Paystack can repeat a webhook
        with self.captureOnCommitCallbacks(execute=True):
            record_transfer("transfer.success", {"reference": "w1"})
        email = self.the_email()
        self.assertEqual(email.subject, "Your withdrawal has been sent")
        self.assertIn("₦5,000", email.body)
        self.assertIn("GTBank account ending in 6789", email.body)
        self.assertNotIn("0123456789", email.body)
        self.assertEqual(Notification.objects.filter(recipient=self.artisan).count(), 1)

    def test_a_bank_refusal_says_to_check_the_bank_details(self):
        self.withdrawal()
        with self.captureOnCommitCallbacks(execute=True):
            record_transfer("transfer.failed", {"reference": "w1"})
        email = self.the_email()
        self.assertEqual(email.subject, "We couldn't send your withdrawal")
        self.assertIn("The bank didn't accept the transfer. Please check your bank details", email.body)
        self.assertEqual(self.balance(), Decimal("5000"))

    def test_a_problem_with_our_paystack_account_isn_t_shown(self):
        withdrawal = self.withdrawal("PENDING")
        self.client.force_authenticate(self.admin)
        with patch("services.views.payouts.send_transfer", side_effect=PaystackError("Your balance is not enough")), \
                self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/api/admin/withdrawals/{withdrawal.id}/approve")
        email = self.the_email()
        self.assertIn("back in your HandWorkExpert balance", email.body)
        self.assertNotIn("not enough", email.body)
        self.assertNotIn("bank details", email.body)

    def test_a_rejection_gives_the_reason(self):
        withdrawal = self.withdrawal("PENDING")
        self.client.force_authenticate(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"/api/admin/withdrawals/{withdrawal.id}/reject", {"reason": "The account name doesn't match."})
        self.assertEqual(response.status_code, 200)
        email = self.the_email()
        self.assertEqual(email.subject, "Your withdrawal wasn't approved")
        self.assertIn("Reason: The account name doesn't match.", email.body)
        self.assertEqual(self.balance(), Decimal("5000"))
