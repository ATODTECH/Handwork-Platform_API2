from main.models import Notification
from main.tests import make_user
from services.models.job_models import BookArtisan
from services.models.marketplace_models import JobRequest
from services.models.services_models import Category, Services
from services.test_marketplace import MarketplaceTestCase


class UnlistedServiceTests(MarketplaceTestCase):
    """Requests for a service we don't list: typed by the customer, routed by category, moved later by staff"""

    def setUp(self):
        super().setUp()
        self.home = Category.objects.create(name="Home And Property", description="Home")
        self.home.service.set([self.plumbing, self.tiling])
        self.fashion = Category.objects.create(name="Fashion", description="Clothes")
        self.fashion.service.set([self.tailoring])

    def pool(self, category="home", **overrides):
        return self.published(services=[], custom_service="  Pool   cleaning ", title="Clean my pool",
                              category=self.home.id if category == "home" else None, **overrides)

    def feed(self, provider, query=""):
        self.client.force_authenticate(provider)
        return [item["id"] for item in self.data(self.client.get(f"/api/requests/feed{query}"))]

    def test_a_request_needs_a_service_or_a_typed_one(self):
        self.client.force_authenticate(self.customer)
        response = self.client.post("/api/requests", {
            "title": "Clean my pool", "services": [], "custom_service": "",
            "description": "The pool is green and needs a full clean.",
        }, format="json")
        self.assertIn("services", response.json()["data"])
        job_request = self.pool()
        self.assertEqual((job_request["services"], job_request["custom_service"]), ([], "Pool cleaning"))

    def test_typing_a_service_we_list_picks_it(self):
        job_request = self.draft(services=[], custom_service="plumbing")
        self.assertEqual((job_request["services"], job_request["custom_service"]), ([self.plumbing.id], ""))

    def test_in_a_category_it_goes_to_providers_in_that_category(self):
        job_request = self.pool()
        told = set(Notification.objects.filter(message__startswith="New request").values_list("recipient__email", flat=True))
        self.assertEqual(told, {"ada@example.com", "bayo@example.com"})
        self.assertIn(job_request["id"], self.feed(self.plumber))
        self.assertNotIn(job_request["id"], self.feed(self.tailor))
        self.assertEqual(self.offer(job_request).status_code, 201)
        self.assertEqual(self.offer(job_request, self.tailor).status_code, 400)

    def test_not_listed_shows_to_everyone_under_other_requests(self):
        job_request = self.pool(category=None)
        self.assertNotIn(job_request["id"], self.feed(self.tailor))
        self.assertIn(job_request["id"], self.feed(self.tailor, "?other=true"))
        self.assertEqual(self.feed(self.plumber, "?other=true"), [job_request["id"]])
        self.assertEqual(self.offer(job_request, self.tailor).status_code, 201)

    def test_the_booking_takes_the_typed_name(self):
        job_request = self.pool()
        offer_id = self.data(self.offer(job_request))["id"]
        booking_id = self.data(self.accept(offer_id))["booking_id"]
        booking = BookArtisan.objects.get(pk=booking_id)
        self.assertEqual(booking.service_names(), ["Pool cleaning"])
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.data(self.client.get(f"/api/book/artisan/{booking_id}"))["services"], ["Pool cleaning"])

    def test_staff_list_what_was_typed_and_move_it_onto_a_new_service(self):
        first = self.pool()
        second = self.pool(category=None)
        staff = make_user("staff@example.com", is_staff=True)
        self.client.force_authenticate(staff)
        summary = self.data(self.client.get("/api/admin/requests/unlisted"))
        self.assertEqual(sorted((row["name"], row["count"]) for row in summary), [("Pool cleaning", 1), ("Pool cleaning", 1)])
        self.assertEqual(len(self.data(self.client.get("/api/admin/requests?status=unlisted"))), 2)

        response = self.client.post(f"/api/admin/requests/{first['id']}/assign-service",
                                    {"new_service": "Pool Cleaning", "category": self.home.id}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.data(response)["moved"], 2)
        service = Services.objects.get(name="Pool Cleaning")
        self.assertIn(service, self.home.service.all())
        for item in JobRequest.objects.filter(pk__in=[first["id"], second["id"]]):
            self.assertEqual((item.custom_service, list(item.services.all()), item.category), ("", [service], self.home))
        self.assertTrue(Notification.objects.filter(recipient=self.customer, message__contains="We've listed").exists())
        again = self.client.post(f"/api/admin/requests/{first['id']}/assign-service", {"service": service.id}, format="json")
        self.assertEqual(again.status_code, 400)

    def test_the_feed_says_whether_they_can_offer(self):
        listed = self.published()
        in_category = self.pool()
        not_listed = self.pool(category=None)

        def can_offer(provider):
            self.client.force_authenticate(provider)
            items = self.data(self.client.get("/api/requests/feed?all=true"))
            return {item["id"]: item["can_offer"] for item in items}

        self.assertEqual(can_offer(self.tailor),
                         {listed["id"]: False, in_category["id"]: False, not_listed["id"]: True})
        self.assertEqual(can_offer(self.plumber),
                         {listed["id"]: True, in_category["id"]: True, not_listed["id"]: True})

    def test_moving_to_an_existing_service_or_naming_a_duplicate(self):
        job_request = self.pool()
        self.client.force_authenticate(make_user("staff@example.com", is_staff=True))
        url = f"/api/admin/requests/{job_request['id']}/assign-service"
        self.assertEqual(self.client.post(url, {"new_service": "tiling"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(url, {}, format="json").status_code, 400)
        response = self.client.post(url, {"service": self.tiling.id, "same_name": False}, format="json")
        self.assertEqual(self.data(response)["request"]["services"], ["Tiling"])
