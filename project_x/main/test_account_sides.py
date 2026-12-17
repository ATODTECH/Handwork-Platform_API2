"""One login with a customer side, an artisan side, or both (main/sides.py)"""
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from rest_framework.serializers import ValidationError

from chat.messaging import request_thread_problem
from chat.middleware import get_user_from_token
from chat.models import Message
from main.contacts import normalise_contact
from main.models import BankDetails, Notification, OnboardingLevel, Skill, User
from main.serializers.auth_serializers import RatingSerializers, session_for
from main.tests import ApiTestCase, make_user
from referrals.models import Referral, ReferralCode
from services.models.job_models import BookArtisan
from services.models.marketplace_models import JobRequest, Offer
from services.test_marketplace import MarketplaceTestCase
from support.models import SupportTicket

PASSWORD = "Secret#123"


class SideMixin:
    """Signs in for real, since the side in use comes from the token"""

    def setUp(self):
        cache.clear()
        super().setUp()

    def sign_in(self, user):
        self.client.force_authenticate(None)
        self.client.credentials()
        response = self.client.post("/signin/client", {"email": user.email, "password": PASSWORD})
        self.assertEqual(response.status_code, 200, response.content)
        return self.use(self.data(response))

    def use(self, session):
        self.client.force_authenticate(None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {session['access']}")
        return session

    def add(self, side):
        return self.client.post("/api/account/sides", {"side": side}, format="json")

    def switch(self, side):
        response = self.client.post("/api/account/switch", {"side": side}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        return self.use(self.data(response))

    def both_sides(self, user, side):
        """Gives an account its other side directly, and signs it in on `side`"""
        user.customer_since = user.customer_since or timezone.now()
        user.artisan_since = user.artisan_since or timezone.now()
        user.role = side
        user.save()
        return self.sign_in(user)


class ContactFormatTests(SimpleTestCase):
    def test_one_spelling_per_number(self):
        for written in ("08141366380", "+2348141366380", "2348141366380", "8141366380", "+234 814 136 6380",
                        "+23408141366380", "0814-136-6380", "002348141366380"):
            self.assertEqual(normalise_contact(written), "+2348141366380", written)

    def test_other_countries_and_odd_values_are_left_alone(self):
        self.assertEqual(normalise_contact("+447911123456"), "+447911123456")
        self.assertEqual(normalise_contact("12345"), "12345")
        self.assertEqual(normalise_contact(""), "")


class DuplicateAccountTests(SideMixin, ApiTestCase):
    def sign_up(self, path="/api/user", **overrides):
        return self.client.post(path, {
            "first_name": "John", "last_name": "Ade", "email": "John@Example.com", "password": PASSWORD,
            "contact": "08141366380", **overrides,
        }, format="json")

    def test_sign_up_saves_one_format(self):
        self.assertEqual(self.sign_up().status_code, 201)
        user = User.objects.get()
        self.assertEqual((user.email, user.contact), ("john@example.com", "+2348141366380"))
        self.assertIsNotNone(user.customer_since)
        self.assertIsNone(user.artisan_since)

    def test_the_same_email_or_number_written_differently_is_taken(self):
        self.sign_up()
        for path in ("/api/user", "/api/artisan"):
            email = self.sign_up(path, email="JOHN@example.com", contact="08100000000")
            self.assertEqual(email.status_code, 400)
            self.assertIn("email", email.json()["data"])
            number = self.sign_up(path, email="other@example.com", contact="+2348141366380")
            self.assertEqual(number.status_code, 400)
            self.assertIn("contact", number.json()["data"])
        self.assertEqual(User.objects.count(), 1)

    def test_the_same_details_say_how_to_add_the_other_side(self):
        self.sign_up()
        errors = lambda path: self.sign_up(path, email="john@example.com").json()["data"]
        self.assertEqual(errors("/api/artisan"), {"email": ["This email is already registered."],
                                                  "contact": ["This phone number is already registered."]})
        with override_settings(DUAL_ACCOUNTS_ENABLED=True):
            self.assertEqual(errors("/api/artisan")["email"], ["You already have an account. Sign in to add an artisan side."])
            self.assertEqual(errors("/api/user")["email"], ["This email is already registered."])
        User.objects.update(role="ARTISAN", artisan_since=timezone.now(), customer_since=None)
        with override_settings(DUAL_ACCOUNTS_ENABLED=True):
            self.assertEqual(errors("/api/user")["email"], ["You already have an account. Sign in to add a customer side."])

    def test_numbers_saved_before_count_too(self):
        User.objects.filter(pk=make_user("old@example.com").pk).update(contact="08141366380", email="Old@Example.com")
        self.assertIn("contact", self.sign_up(contact="+2348141366380").json()["data"])
        self.assertIn("email", self.sign_up(email="old@example.com", contact="08100000000").json()["data"])

    def test_signing_in_and_resetting_ignore_capitals(self):
        User.objects.filter(pk=make_user("old@example.com").pk).update(email="Old@Example.com")
        for email in ("old@example.com", "OLD@example.com", "Old@Example.com"):
            self.assertEqual(self.client.post("/signin/client", {"email": email, "password": PASSWORD}).status_code, 200)
        with mock.patch("main.views.user_auth.send_email") as sent:
            self.client.post("/api/forgot-password/request-otp", {"email": "old@EXAMPLE.com"})
        self.assertEqual(sent.call_args[0][0], "Old@Example.com")

    def test_saving_your_own_profile_is_not_a_duplicate(self):
        user = make_user("ada@example.com")
        self.client.force_authenticate(user)
        response = self.client.patch(f"/api/user/{user.pk}", {"contact": user.contact, "email": "ADA@example.com"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)

    def test_the_command_lists_duplicates_and_tidies_only_the_rest(self):
        first, second, third = make_user("a@example.com"), make_user("b@example.com"), make_user("c@example.com")
        User.objects.filter(pk=first.pk).update(contact="08141366380")
        User.objects.filter(pk=second.pk).update(contact="+2348141366380")
        User.objects.filter(pk=third.pk).update(contact="08100000000", email="C@example.com")
        out = StringIO()
        call_command("check_duplicate_accounts", stdout=out)
        self.assertIn("contact: 1 shared", out.getvalue())
        third.refresh_from_db()
        self.assertEqual(third.contact, "08100000000")
        call_command("check_duplicate_accounts", "--apply", stdout=out)
        for user in (first, second, third):
            user.refresh_from_db()
        self.assertEqual((third.contact, third.email), ("+2348100000000", "c@example.com"))
        self.assertEqual((first.contact, second.contact), ("08141366380", "+2348141366380"))


class SwitchedOffTests(SideMixin, ApiTestCase):
    """With DUAL_ACCOUNTS_ENABLED off, nothing changes for anyone"""

    def test_no_side_can_be_added(self):
        self.sign_in(make_user("ada@example.com", role="ARTISAN"))
        self.assertEqual(self.data(self.client.get("/api/account/sides"))["can_add"], [])
        self.assertEqual(self.add("USER").status_code, 400)

    def test_turning_it_off_returns_people_to_their_first_side(self):
        user = make_user("chi@example.com")
        with override_settings(DUAL_ACCOUNTS_ENABLED=True):
            self.sign_in(user)
            session = self.use(self.data(self.add("ARTISAN")))
            self.assertEqual(session["role"], "ARTISAN")
            User.objects.filter(pk=user.pk).update(verification_status="APPROVED")
            self.assertEqual(len(self.data(self.client.get("/api/artisan"))), 0)
        # Their artisan token no longer counts, they sign in as a customer, and nobody can find the artisan side
        self.assertEqual(self.data(self.client.get("/api/account/sides"))["side"], "USER")
        self.assertEqual(self.client.get("/api/wallet").status_code, 403)
        self.assertEqual(self.sign_in(user)["role"], "USER")
        self.client.credentials()
        self.assertEqual(self.data(self.client.get("/api/artisan")), [])
        with override_settings(DUAL_ACCOUNTS_ENABLED=True):
            self.assertEqual(len(self.data(self.client.get("/api/artisan"))), 1)

    @override_settings(DUAL_ACCOUNTS_EMAILS=["Ada@example.com"])
    def test_test_accounts_can_have_it_early(self):
        self.sign_in(make_user("ada@example.com", role="ARTISAN"))
        self.assertEqual(self.add("USER").status_code, 201)
        self.sign_in(make_user("bayo@example.com", role="ARTISAN"))
        self.assertEqual(self.add("USER").status_code, 400)


@override_settings(DUAL_ACCOUNTS_ENABLED=True)
class AddAndSwitchTests(SideMixin, ApiTestCase):
    def test_an_artisan_adds_a_customer_side_and_uses_it_straight_away(self):
        ada = make_user("ada@example.com", role="ARTISAN", onboardingComplete=True, verification_status="APPROVED")
        self.sign_in(ada)
        self.assertEqual(self.data(self.client.get("/api/account/sides"))["can_add"], ["USER"])
        response = self.add("USER")
        self.assertEqual(response.status_code, 201, response.content)
        session = self.use(self.data(response))
        self.assertEqual((session["role"], session["sides"], session["onboardingComplete"]), ("USER", ["USER", "ARTISAN"], True))
        ada.refresh_from_db()
        # Their artisan side is untouched
        self.assertEqual((ada.onboardingComplete, ada.verification_status), (True, "APPROVED"))
        self.assertEqual(self.client.get("/api/wallet").status_code, 403)
        self.switch("ARTISAN")
        self.assertEqual(self.client.get("/api/wallet").status_code, 200)

    def test_a_customer_adding_an_artisan_side_goes_through_onboarding_and_review(self):
        chi = make_user("chi@example.com")
        chi.refresh_from_db()
        self.assertTrue(chi.onboardingComplete)
        self.sign_in(chi)
        session = self.use(self.data(self.add("ARTISAN")))
        self.assertEqual((session["role"], session["onboardingComplete"]), ("ARTISAN", False))
        chi.refresh_from_db()
        self.assertEqual((chi.onboardingComplete, chi.verification_status), (False, "PENDING"))
        self.assertTrue(OnboardingLevel.objects.get(user=chi).level_1)

        staff = make_user("admin@example.com", is_staff=True, is_superuser=True)
        self.client.credentials()
        self.client.force_authenticate(staff)
        self.assertEqual(self.data(self.client.get("/api/admin/artisans/counts")), mock.ANY)
        self.assertEqual(self.data(self.client.get("/api/admin/artisans?status=pending")), [])
        self.assertEqual(self.client.post(f"/api/admin/artisans/{chi.pk}/approve").status_code, 400)

        # Nobody finds them yet, and their customer side still works
        self.client.force_authenticate(None)
        self.assertEqual(self.data(self.client.get("/api/artisan")), [])
        self.use(session)
        back = self.switch("USER")
        self.assertTrue(back["onboardingComplete"])

        # Bank details finish onboarding, and then staff see them
        self.switch("ARTISAN")
        Skill.objects.create(artisan=chi, description="Sewing")
        BankDetails.objects.create(artisan=chi, name="GTBank", account_number="0123456789", account_name="Chi")
        self.client.credentials()
        self.client.force_authenticate(staff)
        self.assertEqual([row["id"] for row in self.data(self.client.get("/api/admin/artisans?status=pending"))], [str(chi.pk)])

    def test_the_side_survives_refreshing_and_signing_in_again(self):
        ada = make_user("ada@example.com", role="ARTISAN")
        self.sign_in(ada)
        session = self.use(self.data(self.add("USER")))
        refreshed = self.data(self.client.post("/api/token/refresh/", {"refresh": session["refresh"]}))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {refreshed['access']}")
        self.assertEqual(self.data(self.client.get("/api/account/sides"))["side"], "USER")
        self.assertEqual(self.sign_in(ada)["role"], "USER")

    def test_two_devices_can_be_on_different_sides(self):
        ada = make_user("ada@example.com", role="ARTISAN")
        phone = self.sign_in(ada)
        laptop = self.data(self.add("USER"))
        self.use(phone)
        self.assertEqual(self.data(self.client.get("/api/account/sides"))["side"], "ARTISAN")
        self.use(laptop)
        self.assertEqual(self.data(self.client.get("/api/account/sides"))["side"], "USER")

    def test_a_side_you_dont_have_is_refused(self):
        chi = make_user("chi@example.com")
        self.sign_in(chi)
        self.assertEqual(self.client.post("/api/account/switch", {"side": "ARTISAN"}, format="json").status_code, 403)
        self.assertEqual(self.client.post("/api/account/switch", {"side": "ADMIN"}, format="json").status_code, 400)
        self.assertEqual(self.add("USER").status_code, 400)
        # Even a token that says so
        self.use(session_for(chi, "ARTISAN"))
        self.assertEqual(self.client.get("/api/wallet").status_code, 403)

    def test_it_needs_signing_in_and_staff_cannot(self):
        self.assertEqual(self.add("ARTISAN").status_code, 401)
        self.sign_in(make_user("admin@example.com", is_staff=True, is_superuser=True))
        self.assertEqual(self.data(self.client.get("/api/account/sides"))["can_add"], [])
        self.assertEqual(self.add("ARTISAN").status_code, 400)

    def test_notifications_stay_with_their_side(self):
        ada = make_user("ada@example.com", role="ARTISAN")
        self.both_sides(ada, "ARTISAN")
        for side in ("USER", "ARTISAN", ""):
            Notification.objects.create(recipient=ada, message=f"for {side or 'both'}", notification_type="BOOKING", side=side)
        seen = lambda: {row["message"] for row in self.data(self.client.get("/api/notifications"))}
        self.assertEqual(seen(), {"for ARTISAN", "for both"})
        self.client.post("/api/notifications/mark-all-read")
        self.assertEqual(self.data(self.client.get("/api/account/sides"))["unread"], {"USER": 1, "ARTISAN": 0})
        self.switch("USER")
        self.assertEqual(seen(), {"for USER", "for both"})

    def test_the_live_chat_takes_access_tokens_only(self):
        session = self.both_sides(make_user("ada@example.com", role="ARTISAN"), "USER")
        self.assertTrue(get_user_from_token.func(session["refresh"]).is_anonymous)
        self.assertEqual(get_user_from_token.func(session["access"]).side, "USER")

    def test_deactivating_stops_both_sides_and_reactivating_restores_them(self):
        ada = make_user("ada@example.com", role="ARTISAN")
        self.both_sides(ada, "USER")
        User.objects.filter(pk=ada.pk).update(is_active=False)
        self.assertEqual(self.client.get("/api/account/sides").status_code, 401)
        self.client.credentials()
        self.assertEqual(self.client.post("/signin/client", {"email": ada.email, "password": PASSWORD}).status_code, 401)
        User.objects.filter(pk=ada.pk).update(is_active=True)
        self.assertEqual(self.sign_in(ada)["sides"], ["USER", "ARTISAN"])


@override_settings(DUAL_ACCOUNTS_ENABLED=True)
class PasswordBeforeMoneyTests(SideMixin, ApiTestCase):
    def setUp(self):
        super().setUp()
        self.ada = make_user("ada@example.com", role="ARTISAN", onboardingComplete=True, verification_status="APPROVED",
                             wallet_balance=Decimal("20000"))
        self.bank = BankDetails.objects.create(artisan=self.ada, name="GTBank", account_number="0123456789",
                                               account_name="Ada", bank_code="058", recipient_code="RCP_1")

    def withdraw(self, **extra):
        return self.client.post("/api/withdrawals", {"amount": "5000", **extra}, format="json")

    def test_one_sided_artisans_are_not_asked(self):
        self.sign_in(self.ada)
        self.assertEqual(self.withdraw().status_code, 201)

    def test_withdrawing_needs_the_password(self):
        self.both_sides(self.ada, "ARTISAN")
        self.assertIn("password", self.withdraw().json()["data"])
        self.assertIn("password", self.withdraw(password="Wrong#123").json()["data"])
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.wallet_balance, Decimal("20000"))
        self.assertEqual(self.withdraw(password=PASSWORD).status_code, 201)

    def test_changing_bank_details_needs_it_too(self):
        self.both_sides(self.ada, "ARTISAN")
        change = lambda **extra: self.client.put(f"/api/bank_details/{self.bank.pk}", {"payment_on_delivery": True, **extra}, format="json")
        self.assertIn("password", change().json()["data"])
        self.assertEqual(change(password=PASSWORD).status_code, 200)

    def test_guessing_is_limited(self):
        self.both_sides(self.ada, "ARTISAN")
        for _ in range(8):
            self.withdraw(password="Wrong#123")
        self.assertEqual(self.withdraw(password=PASSWORD).status_code, 429)


@override_settings(DUAL_ACCOUNTS_ENABLED=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class BothSidesMarketplaceTests(SideMixin, MarketplaceTestCase):
    """Ada is an approved plumber who also hires people"""

    def setUp(self):
        super().setUp()
        self.both_sides(self.plumber, "USER")

    def booking_payload(self, artisan):
        return {"artisan": str(artisan.pk), "services": [self.plumbing.id], "description": "Sink", "budget": "15000",
                "address": "3 Fadeyi Street", "scheduled_date": str(timezone.localdate() + timedelta(days=2)), "scheduled_time": "10:00"}

    def request_payload(self, **extra):
        return {"title": "Leaking kitchen sink", "services": [self.plumbing.id], "state": "Lagos", "city": "Yaba",
                "description": "Water drips from under the sink whenever the tap runs.", "address": "3 Fadeyi Street", **extra}

    def own_request(self):
        response = self.client.post("/api/requests", self.request_payload(), format="json")
        self.assertEqual(response.status_code, 201, response.content)
        job_request = self.data(response)
        self.assertEqual(self.client.post(f"/api/requests/{job_request['id']}/publish").status_code, 200)
        return job_request

    # ── Working as two people's worth of one person ──

    def test_hiring_another_artisan_and_being_hired_at_the_same_time(self):
        hired = self.client.post("/api/book/artisan", self.booking_payload(self.plumber2), format="json")
        self.assertEqual(hired.status_code, 201, hired.content)
        # Being on the customer side doesn't stop anyone booking them
        self.sign_in(self.customer)
        booked = self.client.post("/api/book/artisan", self.booking_payload(self.plumber), format="json")
        self.assertEqual(booked.status_code, 201, booked.content)

        self.sign_in(self.plumber)
        ids = lambda path: [row["id"] for row in self.data(self.client.get(path))]
        chats = lambda: [row["booking_id"] for row in self.data(self.client.get("/api/conversations"))]
        self.assertEqual((ids("/api/book/artisan"), ids("/api/my_bookings")), ([self.data(hired)["id"]],) * 2)
        self.assertEqual(chats(), [self.data(hired)["id"]])
        self.switch("ARTISAN")
        self.assertEqual((ids("/api/book/artisan"), ids("/api/my_bookings")), ([self.data(booked)["id"]],) * 2)
        self.assertEqual(chats(), [self.data(booked)["id"]])
        sides = dict(Notification.objects.filter(recipient=self.plumber, notification_type="BOOKING").values_list("message", "side"))
        self.assertEqual(sorted(sides.values()), ["ARTISAN", "USER"])

    def test_each_side_does_only_its_own_things(self):
        self.assertEqual(self.client.get("/api/requests/feed").status_code, 403)
        self.assertEqual(self.client.get("/api/wallet").status_code, 403)
        self.switch("ARTISAN")
        self.assertEqual(self.client.post("/api/book/artisan", self.booking_payload(self.plumber2), format="json").status_code, 403)
        self.assertEqual(self.client.post("/api/requests", self.request_payload(), format="json").status_code, 403)

    def test_an_artisan_acting_as_a_customer_keeps_their_surname_private(self):
        job_request = self.own_request()
        request = JobRequest.objects.get(pk=job_request["id"])
        Message.objects.create(request=request, provider=self.plumber2, sender=self.plumber, text="Hello")
        Message.objects.create(request=request, provider=self.plumber2, sender=self.plumber2, text="Hi")
        self.sign_in(self.plumber2)
        rows = self.data(self.client.get(f"/api/requests/{request.pk}/messages"))["messages"]
        self.assertEqual([(row["sender_name"], row["sender_role"]) for row in rows], [("Ada", "USER"), ("Bayo Test", "ARTISAN")])

    # ── Nobody deals with themselves ──

    def test_cannot_book_yourself(self):
        response = self.client.post("/api/book/artisan", self.booking_payload(self.plumber), format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("artisan", response.json()["data"])

    def test_the_database_refuses_it_too(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            BookArtisan.objects.create(client=self.plumber, artisan=self.plumber, description="x", budget=1,
                                       address="x", scheduled_date=timezone.localdate(), scheduled_time="10:00")

    def test_cannot_send_yourself_a_private_request(self):
        private = lambda who: self.client.post("/api/requests", self.request_payload(visibility="PRIVATE", target_provider=str(who.pk)), format="json")
        self.assertEqual(private(self.plumber).status_code, 400)
        self.assertEqual(private(self.plumber2).status_code, 201)

    def test_own_requests_are_not_work_to_find_or_offer_on(self):
        job_request = self.own_request()
        told = Notification.objects.filter(message__startswith="New request").values_list("recipient__email", flat=True)
        self.assertEqual(set(told), {"bayo@example.com"})
        self.switch("ARTISAN")
        self.assertEqual(self.data(self.client.get("/api/requests/feed")), [])
        self.assertEqual(self.data(self.client.get("/api/requests/feed?all=true")), [])
        self.assertEqual(self.client.get(f"/api/requests/{job_request['id']}").status_code, 404)
        offer = self.client.post("/api/offers", {"request": job_request["id"], "price": "20000", "completion_days": 1,
                                                 "description": "Replace the trap and reseal."}, format="json")
        self.assertEqual(offer.status_code, 400)
        self.assertFalse(Offer.objects.exists())

    def test_cannot_message_yourself(self):
        request = JobRequest.objects.get(pk=self.own_request()["id"])
        self.assertEqual(request_thread_problem(request, self.plumber, self.plumber), "You can't message yourself.")
        response = self.client.post(f"/api/requests/{request.pk}/messages", {"provider": str(self.plumber.pk), "text": "Hi"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_not_in_your_own_search(self):
        listed = lambda: {row["id"] for row in self.data(self.client.get("/api/artisan"))}
        self.assertNotIn(str(self.plumber.pk), listed())
        found = self.data(self.client.get("/api/service?search=Plumb"))
        self.assertNotIn(str(self.plumber.pk), [row["id"] for row in found[0]["artisans"]])
        self.sign_in(self.customer)
        self.assertIn(str(self.plumber.pk), listed())

    def test_cannot_review_yourself(self):
        # The database won't hold such a job, so check the rule on one that was never saved
        own_job = BookArtisan(client=self.plumber, artisan=self.plumber, status="Released")
        serializer = RatingSerializers(context={"request": mock.Mock(user=self.plumber)})
        with self.assertRaisesMessage(ValidationError, "You can't review yourself."):
            serializer.validate_booking(own_job)

    # ── Everything else that asks which side ──

    def test_adding_a_side_is_not_a_referral_but_inviting_works_from_both(self):
        code = ReferralCode.for_user(self.plumber).code
        new = {"first_name": "Ngozi", "last_name": "A", "password": PASSWORD, "referral_code": code}
        self.client.credentials()
        self.client.post("/api/user", {**new, "email": "n1@example.com", "contact": "08100000001"}, format="json")
        self.client.post("/api/artisan", {**new, "email": "n2@example.com", "contact": "08100000002"}, format="json")
        self.assertEqual(set(Referral.objects.values_list("referred__email", "role")), {("n1@example.com", "USER"), ("n2@example.com", "ARTISAN")})
        self.sign_in(User.objects.get(email="n1@example.com"))
        self.client.post("/api/account/sides", {"side": "ARTISAN", "referral_code": code}, format="json")
        self.assertEqual(Referral.objects.count(), 2)
        self.sign_in(self.plumber)
        self.assertEqual(len(self.data(self.client.get("/api/referrals/me"))["referrals"]), 1)

    def test_support_and_staff_see_which_side(self):
        self.client.post("/api/support/tickets", {"category": "OTHER", "subject": "Help me", "message": "Something went wrong here."}, format="json")
        self.assertEqual(SupportTicket.objects.get().side, "USER")
        self.client.credentials()
        self.client.force_authenticate(make_user("admin@example.com", is_staff=True, is_superuser=True))
        ticket = self.data(self.client.get("/api/admin/support"))[0]
        self.assertEqual((ticket["side"], ticket["contact"]["user"]["sides"]), ("USER", ["USER", "ARTISAN"]))
        counts = self.data(self.client.get("/api/admin/users/counts"))
        self.assertEqual((counts["customers"], counts["artisans"], counts["both"]), (3, 4, 1))
        overview = self.data(self.client.get("/api/admin/overview"))
        self.assertEqual((overview["customers"]["total"], overview["artisans"]["approved"]), (3, 3))
