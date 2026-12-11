from decimal import Decimal
from unittest import mock

from django.utils import timezone

from main.models import BankDetails, Notification
from main.tests import BookingTestCase, make_user
from services.models.job_models import AdvanceRequest, Transaction, Withdrawal


class AdvanceTests(BookingTestCase):
    """Artisan asks for up to half of a paid job upfront; the customer confirms; an admin releases it"""

    def setUp(self):
        super().setUp()
        self.admin = make_user("admin@example.com", is_staff=True, is_superuser=True)

    def paid(self, **extra):
        return self.booking(**{"status": "Paid", "agreed_amount": 20000, "fully_paid_at": timezone.now(),
                               "payment_reference": "full_1_1", **extra})

    def ask(self, booking, amount="6000", reason="Pipes, fittings and sealant"):
        self.client.force_authenticate(self.artisan)
        return self.client.post("/api/advances", {"booking": booking.id, "amount": amount, "reason": reason}, format="json")

    def as_customer(self):
        self.client.force_authenticate(self.customer)

    def confirmed(self, booking, amount="6000"):
        advance_id = self.data(self.ask(booking, amount))["id"]
        self.as_customer()
        self.client.post(f"/api/advances/{advance_id}/approve", {"acknowledged": True}, format="json")
        return AdvanceRequest.objects.get(pk=advance_id)

    def release(self, advance, transfer=None):
        self.client.force_authenticate(self.admin)
        with mock.patch("services.views.payouts.send_transfer", return_value=transfer or {"status": "pending"}) as send:
            response = self.client.post(f"/api/admin/advances/{advance.id}/release")
        return response, send

    def wallet(self):
        self.artisan.refresh_from_db()
        return self.artisan.wallet_balance

    def test_only_paid_jobs_take_advances(self):
        booking = self.booking(status="Accepted", agreed_amount=20000)
        self.assertEqual(self.ask(booking).status_code, 400)
        booking = self.paid(status="Completed")
        self.assertEqual(self.ask(booking).status_code, 400)

    def test_at_most_half_of_what_the_customer_paid(self):
        booking = self.paid(referral_discount=Decimal("1000"))
        response = self.ask(booking, "9600")
        self.assertEqual(response.status_code, 400)
        self.assertIn("₦9,500", response.json()["data"]["amount"][0])
        self.assertEqual(self.ask(booking, "9500").status_code, 201)

    def test_a_request_needs_a_reason_and_one_at_a_time(self):
        booking = self.paid()
        self.assertEqual(self.ask(booking, reason="stuff").status_code, 400)
        self.assertEqual(self.ask(booking).status_code, 201)
        self.assertTrue(Notification.objects.filter(recipient=self.customer, message__contains="upfront").exists())
        self.assertEqual(self.ask(booking, "1000").status_code, 400)

    def test_only_the_jobs_artisan_and_customer_act_on_it(self):
        booking = self.paid()
        advance_id = self.data(self.ask(booking))["id"]
        self.client.force_authenticate(self.other_customer)
        self.assertEqual(self.client.post(f"/api/advances/{advance_id}/approve").status_code, 404)
        self.client.force_authenticate(self.artisan)
        self.assertEqual(self.client.post(f"/api/advances/{advance_id}/approve").status_code, 404)
        self.as_customer()
        response = self.client.post("/api/advances", {"booking": booking.id, "amount": "100", "reason": "Pipes and fittings"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_confirming_needs_the_tick_and_keeps_what_they_agreed_to(self):
        booking = self.paid()
        advance_id = self.data(self.ask(booking))["id"]
        self.as_customer()
        pending = self.data(self.client.get("/api/advances"))[0]
        self.assertIn("₦6,000 advance", pending["acknowledgement"])
        self.assertIsNone(pending["customer_acknowledged_at"])

        response = self.client.post(f"/api/advances/{advance_id}/approve")
        self.assertEqual(response.status_code, 400)
        self.assertIn("acknowledged", response.json()["data"])
        self.assertEqual(self.client.post(f"/api/advances/{advance_id}/approve", {"acknowledged": False},
                                          format="json").status_code, 400)
        self.assertEqual(AdvanceRequest.objects.get(pk=advance_id).status, "PENDING")

        response = self.client.post(f"/api/advances/{advance_id}/approve", {"acknowledged": True}, format="json")
        self.assertEqual(self.data(response)["status"], "APPROVED")
        advance = AdvanceRequest.objects.get(pk=advance_id)
        self.assertEqual(advance.customer_acknowledgement, pending["acknowledgement"])
        self.assertIsNotNone(advance.customer_acknowledged_at)
        # Staff see it too
        self.client.force_authenticate(self.admin)
        seen = self.data(self.client.get(f"/api/admin/advances/{advance_id}"))
        self.assertEqual(seen["customer_acknowledgement"], pending["acknowledgement"])

    def test_customer_declines_or_artisan_withdraws(self):
        booking = self.paid()
        advance_id = self.data(self.ask(booking))["id"]
        self.as_customer()
        response = self.client.post(f"/api/advances/{advance_id}/decline", {"reason": "Materials are already on site"}, format="json")
        self.assertEqual((self.data(response)["status"], self.data(response)["note"]), ("DECLINED", "Materials are already on site"))
        advance_id = self.data(self.ask(booking))["id"]
        response = self.client.post(f"/api/advances/{advance_id}/cancel")
        self.assertEqual(self.data(response)["status"], "CANCELLED")

    def test_staff_can_only_release_what_the_customer_confirmed(self):
        booking = self.paid()
        advance = AdvanceRequest.objects.get(pk=self.data(self.ask(booking))["id"])
        response, send = self.release(advance)
        self.assertEqual(response.status_code, 400)
        send.assert_not_called()
        self.as_customer()
        self.client.post(f"/api/advances/{advance.id}/approve", {"acknowledged": True}, format="json")
        # Support staff (not admins) can see it but not pay it out
        self.client.force_authenticate(make_user("support@example.com", is_staff=True))
        self.assertEqual(len(self.data(self.client.get("/api/admin/advances?status=awaiting"))), 1)
        self.assertEqual(self.client.post(f"/api/admin/advances/{advance.id}/release").status_code, 403)

    def test_releasing_sends_it_to_a_verified_bank(self):
        BankDetails.objects.create(artisan=self.artisan, name="GTBank", bank_code="058", account_number="1111111111",
                                   account_name="ADA TEST", recipient_code="RCP_1")
        advance = self.confirmed(self.paid())
        response, send = self.release(advance, {"status": "pending", "transfer_code": "TRF_1"})
        body = self.data(response)
        self.assertEqual((body["status"], body["withdrawal_status"], body["sent_to_bank"]), ("RELEASED", "PROCESSING", True))
        withdrawal = Withdrawal.objects.get()
        send.assert_called_once_with(Decimal("6000.00"), "RCP_1", withdrawal.reference, "Handwork Expert job advance")
        self.assertEqual(self.wallet(), 0)
        self.assertEqual(Transaction.objects.get(transaction_type="ADVANCE").net_amount, 6000)
        again, _ = self.release(advance)
        self.assertEqual(again.status_code, 400)

    def test_without_a_bank_it_goes_to_the_wallet(self):
        advance = self.confirmed(self.paid())
        response, send = self.release(advance)
        self.assertFalse(self.data(response)["sent_to_bank"])
        send.assert_not_called()
        self.assertEqual(self.wallet(), 6000)

    def test_the_cap_counts_advances_already_had(self):
        booking = self.paid()
        self.release(self.confirmed(booking))
        response = self.ask(booking, "5000")
        self.assertIn("₦4,000", response.json()["data"]["amount"][0])
        self.assertEqual(self.ask(booking, "4000").status_code, 201)

    def test_the_rest_is_paid_when_the_job_is_released(self):
        booking = self.paid()
        self.release(self.confirmed(booking))
        booking.status = "Completed"
        booking.save()
        self.as_customer()
        self.client.post(f"/api/book/{booking.id}/confirm")
        # 90% of ₦20,000 is ₦18,000: ₦6,000 came as the advance, ₦12,000 now
        self.assertEqual(self.wallet(), 18000)
        earning = Transaction.objects.get(transaction_type="EARNING")
        self.assertEqual((earning.gross_amount, earning.net_amount), (20000, 18000))
        self.assertTrue(Notification.objects.filter(recipient=self.artisan, message__contains="₦12,000.00 for your job").exists())

    def test_reporting_a_problem_closes_open_requests(self):
        booking = self.paid()
        advance = self.confirmed(booking)
        self.as_customer()
        self.client.post(f"/api/book/{booking.id}/report", {"reason": "The artisan hasn't shown up"}, format="json")
        advance.refresh_from_db()
        self.assertEqual(advance.status, "CANCELLED")
        response, _ = self.release(advance)
        self.assertEqual(response.status_code, 400)

    def disputed_after_advance(self):
        booking = self.paid()
        self.release(self.confirmed(booking))
        booking.refresh_from_db()
        booking.status = "Disputed"
        booking.save()
        self.client.force_authenticate(self.admin)
        return booking

    @mock.patch("services.views.admin_bookings.refund_charge", return_value={"status": "pending"})
    def test_a_refund_leaves_out_the_advance(self, refund):
        booking = self.disputed_after_advance()
        response = self.client.post(f"/api/admin/bookings/{booking.id}/resolve", {"outcome": "refund", "note": "No-show"}, format="json")
        self.assertEqual(self.data(response)["status"], "Refunded")
        refund.assert_called_once_with("full_1_1", Decimal("14000.00"))
        self.assertEqual(self.wallet(), 6000)

    @mock.patch("services.views.admin_bookings.refund_charge", return_value={"status": "pending"})
    def test_a_refund_can_take_the_advance_back(self, refund):
        booking = self.disputed_after_advance()
        response = self.client.post(f"/api/admin/bookings/{booking.id}/resolve",
                                    {"outcome": "refund", "note": "No-show", "recover_advance": True}, format="json")
        self.assertEqual(response.status_code, 200)
        refund.assert_called_once_with("full_1_1", None)
        self.assertEqual(self.wallet(), 0)
        # The artisan sees why their balance went down
        self.client.force_authenticate(self.artisan)
        activity = self.data(self.client.get("/api/wallet"))["activity"]
        self.assertEqual(activity[0]["kind"], "advance_back")
        self.assertEqual(Decimal(str(activity[0]["amount"])), Decimal("6000"))

    @mock.patch("services.views.admin_bookings.refund_charge", return_value={"status": "pending"})
    def test_taking_the_advance_back_needs_it_in_the_wallet(self, refund):
        booking = self.disputed_after_advance()
        self.artisan.wallet_balance = Decimal("100")
        self.artisan.save()
        response = self.client.post(f"/api/admin/bookings/{booking.id}/resolve",
                                    {"outcome": "refund", "note": "No-show", "recover_advance": True}, format="json")
        self.assertEqual(response.status_code, 400)
        refund.assert_not_called()

    def test_bookings_show_advances_to_their_people(self):
        booking = self.paid()
        self.ask(booking)
        self.as_customer()
        advance = self.data(self.client.get(f"/api/book/artisan/{booking.id}"))["advance"]
        self.assertEqual((advance["cap"], advance["available"], advance["can_request"]), ("10000.00", "4000.00", False))
        self.assertEqual(advance["requests"][0]["status"], "PENDING")

    def test_staff_notifications_list_confirmed_requests(self):
        self.confirmed(self.paid())
        self.client.force_authenticate(self.admin)
        body = self.data(self.client.get("/api/admin/notifications"))
        self.assertEqual(body["needs_action_by_kind"].get("ADVANCE_REQUESTED"), 1)
        self.assertEqual(self.data(self.client.get("/api/admin/overview"))["advances"]["awaiting"], 1)
