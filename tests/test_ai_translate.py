import json

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from helpdesk.ai import translate
from helpdesk.ai.client import MockBackend
from helpdesk.ai.models import FollowUpTranslation
from helpdesk.models import FollowUp, Queue, Ticket

User = get_user_model()


class TranslateFollowUpTests(TestCase):
    def setUp(self):
        self.queue = Queue.objects.create(title="Support", slug="support")
        self.ticket = Ticket.objects.create(
            title="Hola", queue=self.queue, description="Necesito ayuda"
        )
        self.followup = FollowUp.objects.create(
            ticket=self.ticket,
            title="Customer reply",
            comment="El **pago** no funciona.",
            public=True,
            date=timezone.now(),
        )

    def test_translation_is_stored_and_cached(self):
        backend = MockBackend()
        row = translate.translate_followup(self.followup, "de", backend=backend)
        self.assertEqual(row.language, "de")
        self.assertEqual(row.source_language, "en")
        self.assertIn("mock translation to de", row.text)
        self.assertEqual(len(backend.calls), 1)

        again = translate.translate_followup(self.followup, "de", backend=backend)
        self.assertEqual(again.pk, row.pk)
        self.assertEqual(len(backend.calls), 1, "cache hit must not call the model")

        translate.translate_followup(self.followup, "fr", backend=backend)
        self.assertEqual(len(backend.calls), 2)
        self.assertEqual(FollowUpTranslation.objects.count(), 2)

    def test_force_regenerates(self):
        backend = MockBackend()
        translate.translate_followup(self.followup, "de", backend=backend)
        translate.translate_followup(self.followup, "de", backend=backend, force=True)
        self.assertEqual(len(backend.calls), 2)
        self.assertEqual(FollowUpTranslation.objects.count(), 1)

    @override_settings(HELPDESK_AI_TRANSLATE_TARGET_LANGUAGE=None)
    def test_target_language_defaults(self):
        self.assertEqual(translate.target_language("  FR "), "fr")
        with self.settings(LANGUAGE_CODE="en-us"):
            self.assertEqual(translate.target_language(None), "en-us")


class TranslateViewTests(TestCase):
    def setUp(self):
        self.queue = Queue.objects.create(title="Support", slug="support")
        self.ticket = Ticket.objects.create(
            title="Hola", queue=self.queue, description="Necesito ayuda"
        )
        self.followup = FollowUp.objects.create(
            ticket=self.ticket,
            title="Customer reply",
            comment="El pago no funciona. <script>alert(1)</script>",
            public=True,
            date=timezone.now(),
        )
        self.staff = User.objects.create_user(
            "staff", "staff@example.com", "pw", is_staff=True
        )
        self.url = reverse("helpdesk:ai_translate", args=[self.followup.pk])

    def test_requires_staff(self):
        response = self.client.post(self.url, "{}", content_type="application/json")
        self.assertIn(response.status_code, (302, 403))

    def test_translate_returns_safe_html(self):
        self.client.login(username="staff", password="pw")
        response = self.client.post(
            self.url, json.dumps({"language": "de"}), content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["language"], "de")
        self.assertIn("El pago no funciona", data["text"])
        self.assertIn("mock translation to de", data["html"])
        self.assertNotIn("<script>", data["html"])
        self.assertEqual(FollowUpTranslation.objects.count(), 1)

    def test_get_not_allowed(self):
        self.client.login(username="staff", password="pw")
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_ticket_page_shows_translate_button(self):
        self.client.login(username="staff", password="pw")
        response = self.client.get(self.ticket.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.url)
        self.assertContains(response, 'data-ai-action="translate"')

    def test_missing_followup_is_404(self):
        self.client.login(username="staff", password="pw")
        url = reverse("helpdesk:ai_translate", args=[999999])
        response = self.client.post(url, "{}", content_type="application/json")
        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.json()["ok"])
