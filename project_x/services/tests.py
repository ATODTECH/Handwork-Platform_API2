from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APITestCase

from services.catalog import CATALOG
from services.models.services_models import Category, Services

SERVICE_COUNT = len({name.lower() for entry in CATALOG for name, _ in entry["services"]})


def seed(*args):
    call_command("seed_catalog", *args, stdout=StringIO())


class SeedCatalogTests(TestCase):
    def test_creates_every_category_and_service(self):
        seed()
        self.assertEqual(Category.objects.count(), len(CATALOG))
        self.assertEqual(Services.objects.count(), SERVICE_COUNT)
        plumbing = Category.objects.get(name="Home Repairs and Maintenance").service.filter(name="Plumbing")
        self.assertTrue(plumbing.exists())

    def test_running_twice_changes_nothing(self):
        seed()
        seed()
        self.assertEqual(Category.objects.count(), len(CATALOG))
        self.assertEqual(Services.objects.count(), SERVICE_COUNT)

    def test_keeps_rows_added_or_edited_by_hand(self):
        Services.objects.create(name="plumbing", description="Edited in admin")
        Category.objects.create(name="Beauty and personal care", description="Edited in admin")
        seed()
        self.assertEqual(Services.objects.filter(name__iexact="plumbing").count(), 1)
        self.assertEqual(Services.objects.get(name__iexact="plumbing").description, "Edited in admin")
        self.assertEqual(Category.objects.get(name__iexact="Beauty and Personal Care").description, "Edited in admin")
        self.assertTrue(Category.objects.get(name="Home Repairs and Maintenance").service.filter(name="plumbing").exists())

    def test_dry_run_saves_nothing(self):
        seed("--dry-run")
        self.assertFalse(Category.objects.exists())
        self.assertFalse(Services.objects.exists())

    def test_services_endpoint_lists_the_catalogue(self):
        seed()
        response = self.client.get("/api/get_services")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["data"]), SERVICE_COUNT)


class ExpandedCatalogueTests(TestCase):
    """Moving a database that has the old seven-category catalogue onto the expanded one"""

    def setUp(self):
        from main.models import Skill
        from main.tests import make_user
        from services.models.marketplace_models import JobRequest

        self.Skill, self.JobRequest = Skill, JobRequest
        fashion = Category.objects.create(name="Fashion And Beauty", description="Old")
        self.hair = Services.objects.create(name="Hair Styling", description="Braiding, weaving, cutting")
        self.barbing = Services.objects.create(name="Barbing", description="Haircuts")
        fashion.service.set([self.hair, self.barbing])
        self.fashion = fashion
        self.mine = Services.objects.create(name="Pool Cleaning", description="Added by staff")
        fashion.service.add(self.mine)

        self.artisan = make_user("stylist@example.com", role="ARTISAN")
        self.skill = Skill.objects.create(artisan=self.artisan, description="Hair")
        self.skill.services.set([self.hair])
        customer = make_user("customer@example.com")
        self.job_request = JobRequest.objects.create(customer=customer, title="Haircut", description="Low cut",
                                                     category=fashion)
        self.job_request.services.set([self.barbing])

    def expand(self):
        from services.catalog_sync import apply_catalog, tidy_after_expansion

        apply_catalog(Category, Services)
        tidy_after_expansion(Category, Services, self.Skill, self.JobRequest)

    def test_old_rows_are_renamed_and_keep_their_ids(self):
        self.expand()
        self.fashion.refresh_from_db()
        self.hair.refresh_from_db()
        self.assertEqual(self.fashion.name, "Fashion, Clothing and Crafts")
        self.assertEqual((self.hair.name, self.hair.description), ("Hairdressing", "Braiding, weaving, cutting"))
        self.assertEqual(Services.objects.filter(name__iexact="hairdressing").count(), 1)

    def test_services_move_to_the_categories_that_list_them(self):
        self.expand()
        beauty = Category.objects.get(name="Beauty and Personal Care")
        self.assertIn(self.barbing, beauty.service.all())
        self.assertNotIn(self.barbing, self.fashion.service.all())
        # A service staff added themselves keeps its link
        self.assertIn(self.mine, self.fashion.service.all())

    def test_artisans_keep_their_services_and_get_the_split_ones(self):
        self.expand()
        names = set(self.skill.services.values_list("name", flat=True))
        self.assertEqual(names, {"Hairdressing", "Hair braiding"})

    def test_a_request_follows_its_service_to_the_new_category(self):
        self.expand()
        self.job_request.refresh_from_db()
        self.assertEqual(self.job_request.category.name, "Beauty and Personal Care")

    def test_seeding_after_the_move_changes_nothing(self):
        self.expand()
        before = (Category.objects.count(), Services.objects.count())
        seed()
        self.assertEqual((Category.objects.count(), Services.objects.count()), before)


class SignedOutBookingEndpointTests(APITestCase):
    """These read request.user, so with no sign-in they answered 500; now they ask to sign in"""

    def test_they_need_a_sign_in(self):
        self.assertEqual(self.client.get("/api/my_bookings").status_code, 401)
        self.assertEqual(self.client.post("/api/toggle_availability", {"isAvailable": True}, format="json").status_code, 401)
        self.assertEqual(self.client.get("/api/bookings").status_code, 401)
