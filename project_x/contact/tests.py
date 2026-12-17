from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from contact.models import Contact, Subscribe
from main.tests import ApiTestCase, small_image
from support.models import SupportTicket

MESSAGE = {"name": "Bola Visitor", "phoneNumber": "08011112222", "email": "bola@example.com", "message": "Do you work in Abuja?"}


# The throttle counts in the cache; the database cache table doesn't exist in tests
@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    CONTACT_FORM_EMAIL="hello@handworkexpert.com",
    EMAIL_IN_BACKGROUND=False,
)
class ContactFormTests(ApiTestCase):
    def setUp(self):
        cache.clear()

    def test_anyone_can_send_it_without_a_key_and_it_goes_to_the_website_inbox(self):
        response = self.client.post("/v2/contact/api/", MESSAGE, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(Contact.objects.count(), 1)
        self.assertFalse(SupportTicket.objects.exists())
        email = mail.outbox[-1]
        self.assertEqual((email.to, email.reply_to), (["hello@handworkexpert.com"], ["bola@example.com"]))
        self.assertIn("Do you work in Abuja?", email.body)
        self.assertIn("08011112222", email.body)

    def send_files(self, *files):
        return self.client.post("/v2/contact/api/", {**MESSAGE, "attachments": list(files)}, format="multipart")

    def test_files_go_with_the_email(self):
        response = self.send_files(small_image("leak.png"), SimpleUploadedFile("quote.pdf", b"%PDF-1.7 quote", content_type="application/pdf"))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual([(name, content_type) for name, _, content_type in mail.outbox[-1].attachments],
                         [("leak.png", "image/png"), ("quote.pdf", "application/pdf")])
        self.assertEqual(mail.outbox[-1].attachments[1][1], b"%PDF-1.7 quote")

    def test_files_are_optional_in_a_multipart_message(self):
        self.assertEqual(self.client.post("/v2/contact/api/", MESSAGE, format="multipart").status_code, 201)
        self.assertEqual(mail.outbox[-1].attachments, [])

    def test_files_that_are_not_what_they_say_are_refused(self):
        sent = len(mail.outbox)
        renamed_photo = small_image("invoice.exe")
        for upload in (
            SimpleUploadedFile("run.exe", b"MZ", content_type="application/octet-stream"),
            SimpleUploadedFile("fake.png", b"not an image", content_type="image/png"),
            SimpleUploadedFile("fake.pdf", b"MZ not a pdf", content_type="application/pdf"),
            renamed_photo,
        ):
            response = self.send_files(upload)
            self.assertEqual(response.status_code, 400, upload.name)
            self.assertIn("attachments", response.json()["data"])
        self.assertFalse(Contact.objects.exists())
        self.assertEqual(len(mail.outbox), sent)

    def test_too_many_or_too_big_files_are_refused(self):
        self.assertEqual(self.send_files(*[small_image(f"{n}.png") for n in range(4)]).status_code, 400)
        big = SimpleUploadedFile("big.pdf", b"%PDF-" + b"0" * (5 * 1024 * 1024), content_type="application/pdf")
        self.assertEqual(self.send_files(big).status_code, 400)
        self.assertFalse(Contact.objects.exists())

    def test_missing_fields_are_refused(self):
        response = self.client.post("/v2/contact/api/", {"name": "Bola"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.json()["data"])
        self.assertFalse(Contact.objects.exists())

    def test_newsletter_sign_up(self):
        self.assertEqual(self.client.post("/v2/contact/subscribe/api/", {"email": "bola@example.com"}, format="json").status_code, 201)
        self.assertEqual(Subscribe.objects.count(), 1)

    def test_one_visitor_is_limited_to_10_an_hour(self):
        for _ in range(10):
            self.assertEqual(self.client.post("/v2/contact/api/", MESSAGE, format="json").status_code, 201)
        self.assertEqual(self.client.post("/v2/contact/api/", MESSAGE, format="json").status_code, 429)
