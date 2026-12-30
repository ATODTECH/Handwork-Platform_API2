from importlib import import_module

from django.apps import apps
from django.core.cache import cache
from django.test import override_settings

from main.models import User
from main.tests import ApiTestCase, make_user
from referrals.models import Marketer, Referral, ReferralCode, SignupCode


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"], EMAIL_IN_BACKGROUND=False)
class MarketerTests(ApiTestCase):
    def setUp(self):
        cache.clear()  # the sign-up rate limit
        self.admin = make_user("boss@example.com", is_staff=True, is_superuser=True)
        self.support = make_user("help@example.com", is_staff=True)
        self.customer = make_user("chi@example.com")

    def as_user(self, user):
        self.client.force_authenticate(user)
        return self.client

    def add(self, name="Ada Obi", phone="08031234567", state="Lagos", areas=("Yaba", "Ogudu")):
        body = {"name": name, "phone": phone, "state": state, "areas": list(areas)}
        return self.as_user(self.admin).post("/api/admin/marketers", body, format="json")

    def sign_up(self, kind, email, code, contact):
        self.client.force_authenticate(None)
        body = {"first_name": "New", "last_name": "Person", "email": email, "contact": contact, "password": "Secret#123"}
        return self.client.post(f"/api/{kind}", body if code is None else {**body, "referral_code": code}, format="json")

    def test_adding_a_marketer_generates_their_code(self):
        response = self.add(areas=["Yaba", "Ogudu", "yaba"])
        self.assertEqual(response.status_code, 201)
        ada = self.data(response)
        self.assertRegex(ada["code"], r"^[1-9]\d{5}$")
        self.assertEqual(ada["state"], "Lagos")
        self.assertEqual((ada["phone"], ada["areas"], ada["is_active"], ada["signups"]), ("+2348031234567", ["Yaba", "Ogudu"], True, 0))

    def test_codes_differ_by_at_least_two_digits(self):
        codes = [Marketer.objects.create(name=str(i), phone=str(i), areas=["Yaba"]).code for i in range(60)]
        for i, code in enumerate(codes):
            for other in codes[:i]:
                self.assertGreater(sum(a != b for a, b in zip(code, other)), 1)

    def test_only_admins_manage_and_staff_can_look(self):
        ada = self.data(self.add())
        body = {"name": "X", "phone": "08030000000", "state": "Lagos", "areas": ["Yaba"]}
        for user, listing in ((self.support, 200), (self.customer, 403)):
            client = self.as_user(user)
            self.assertEqual(client.get("/api/admin/marketers").status_code, listing)
            self.assertEqual(client.post("/api/admin/marketers", body, format="json").status_code, 403)
            self.assertEqual(client.patch(f"/api/admin/marketers/{ada['id']}", {"name": "X"}, format="json").status_code, 403)
            self.assertEqual(client.post(f"/api/admin/marketers/{ada['id']}/deactivate").status_code, 403)
        self.assertEqual(self.as_user(self.admin).delete(f"/api/admin/marketers/{ada['id']}").status_code, 405)

    def test_checks_the_details(self):
        self.add()
        self.assertIn("phone", self.add(name="Again", phone="+234 803 123 4567").json()["data"])
        self.assertEqual(self.add(phone="abc").status_code, 400)
        self.assertEqual(self.add(phone="08030000001", areas=[]).status_code, 400)
        self.assertEqual(self.add(phone="08030000001", areas=["  "]).status_code, 400)
        self.assertIn("state", self.add(phone="08030000001", state=" ").json()["data"])
        no_state = {"name": "X", "phone": "08030000001", "areas": ["Yaba"]}
        self.assertIn("state", self.client.post("/api/admin/marketers", no_state, format="json").json()["data"])
        self.assertEqual(self.add(name=" ", phone="08030000001").status_code, 400)

    def test_editing_never_changes_the_code(self):
        ada = self.data(self.add())
        response = self.client.patch(f"/api/admin/marketers/{ada['id']}",
                                     {"state": "Abuja", "areas": ["Wuse", "Garki"], "code": "111111", "is_active": False}, format="json")
        edited = self.data(response)
        self.assertEqual((edited["state"], edited["areas"], edited["code"], edited["is_active"]), ("Abuja", ["Wuse", "Garki"], ada["code"], True))

    def test_customers_and_artisans_sign_up_with_the_code(self):
        ada, tunde = self.data(self.add()), self.data(self.add("Tunde Bello", "08121234567"))
        spaced = f" {ada['code'][:3]} {ada['code'][3:]} "
        self.assertEqual(self.sign_up("user", "a@example.com", spaced, "+2348010000001").status_code, 201)
        self.assertEqual(self.sign_up("artisan", "b@example.com", ada["code"], "+2348010000002").status_code, 201)
        self.assertEqual(self.sign_up("user", "c@example.com", tunde["code"], "+2348010000003").status_code, 201)
        # Optional
        self.assertEqual(self.sign_up("user", "d@example.com", None, "+2348010000004").status_code, 201)
        self.assertEqual(self.sign_up("user", "e@example.com", "", "+2348010000005").status_code, 201)
        # Marketers aren't part of Refer & earn
        self.assertFalse(Referral.objects.exists())

        self.as_user(self.support)
        listed = {m["name"]: m["signups"] for m in self.data(self.client.get("/api/admin/marketers"))}
        self.assertEqual(listed, {"Ada Obi": 2, "Tunde Bello": 1})
        users = self.data(self.client.get(f"/api/admin/users?status=all&referral_code={ada['code']}"))
        self.assertEqual({u["email"] for u in users}, {"a@example.com", "b@example.com"})
        self.assertEqual(users[0]["referral"], {"code": ada["code"], "owner": "Ada Obi", "kind": "MARKETER"})
        counts = self.data(self.client.get(f"/api/admin/users/counts?referral_code={ada['code']}"))
        self.assertEqual((counts["all"], counts["customers"], counts["artisans"]), (2, 1, 1))
        everyone = {u["email"]: u["referral"] for u in self.data(self.client.get("/api/admin/users"))}
        self.assertIsNone(everyone["d@example.com"])

    def test_a_wrong_code_is_refused_and_no_account_is_made(self):
        for kind in ("user", "artisan"):
            response = self.sign_up(kind, "a@example.com", "999", "+2348010000001")
            self.assertEqual(response.status_code, 400)
            self.assertIn("recognise this code", str(response.json()["data"]["referral_code"]))
        self.assertFalse(User.objects.filter(email="a@example.com").exists())

    def test_a_deactivated_marketer_keeps_past_sign_ups_only(self):
        ada = self.data(self.add())
        self.sign_up("user", "a@example.com", ada["code"], "+2348010000001")
        off = self.as_user(self.admin).post(f"/api/admin/marketers/{ada['id']}/deactivate")
        self.assertEqual((self.data(off)["is_active"], self.data(off)["signups"]), (False, 1))
        self.assertEqual(self.client.post(f"/api/admin/marketers/{ada['id']}/deactivate").status_code, 400)
        self.assertEqual(self.sign_up("user", "b@example.com", ada["code"], "+2348010000002").status_code, 400)
        self.as_user(self.admin).post(f"/api/admin/marketers/{ada['id']}/reactivate")
        self.assertEqual(self.sign_up("user", "b@example.com", ada["code"], "+2348010000002").status_code, 201)

    def test_a_friend_s_code_still_works_and_shows(self):
        code = ReferralCode.for_user(self.customer).code
        self.assertEqual(self.sign_up("user", "a@example.com", code.lower(), "+2348010000001").status_code, 201)
        self.assertEqual(Referral.objects.get().referrer, self.customer)
        user = self.data(self.as_user(self.support).get(f"/api/admin/users?referral_code={code}"))[0]
        self.assertEqual(user["referral"], {"code": code, "owner": "Chi Test", "kind": "FRIEND"})

    def test_the_code_can_t_be_changed_after_signing_up(self):
        ada = self.data(self.add())
        self.as_user(self.customer).patch(f"/api/user/{self.customer.id}", {"referral_code": ada["code"]}, format="json")
        self.assertFalse(SignupCode.objects.exists())

    def test_the_migration_keeps_earlier_friend_referrals(self):
        friend = make_user("femi@example.com")
        code = ReferralCode.for_user(self.customer).code
        Referral.objects.create(referrer=self.customer, referred=friend, role="USER")
        import_module("referrals.migrations.0003_keep_earlier_referrals").keep_earlier_referrals(apps, None)
        self.assertEqual((friend.signup_code.code, friend.signup_code.friend), (code, self.customer))

    def test_the_migration_splits_the_state_from_areas(self):
        saved = [["Yaba, Lagos", "Ikeja, Lagos"], ["Yaba, Lagos", "Ota, Ogun"], ["Yaba"], ["Lagos"]]
        ids = [Marketer.objects.create(name=str(i), phone=str(i), areas=areas).id for i, areas in enumerate(saved)]
        import_module("referrals.migrations.0005_split_state_from_areas").split_state_from_areas(apps, None)
        after = [Marketer.objects.get(id=pk) for pk in ids]
        self.assertEqual([(m.state, m.areas) for m in after], [("Lagos", ["Yaba", "Ikeja"]), *(("", areas) for areas in saved[1:])])
