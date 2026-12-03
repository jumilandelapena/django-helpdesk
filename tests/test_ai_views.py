import json
from typing import ClassVar
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from helpdesk import settings as helpdesk_settings
from helpdesk.ai import triage
from helpdesk.ai.client import AIError, MockBackend
from helpdesk.models import FollowUp, Queue, Ticket

from .helpers import get_staff_user, get_user, reload_urlconf

URGENT_BILLING = "You charged my invoice twice and the site is down, urgent!"


class AIViewTestCase(TestCase):
    fixtures: ClassVar[list] = ["emailtemplate.json"]

    def setUp(self):
        self.general = Queue.objects.create(title="General", slug="general")
        self.billing = Queue.objects.create(title="Billing", slug="billing")
        self.ticket = Ticket.objects.create(
            title="Help",
            description=URGENT_BILLING,
            queue=self.general,
            submitter_email="c@example.com",
        )
        self.staff = get_staff_user()
        self.client.login(username=self.staff.username, password="password")

    def post(self, name, **kwargs):
        return self.client.post(
            reverse(name, kwargs={"ticket_id": self.ticket.id}),
            data=json.dumps(kwargs),
            content_type="application/json",
        )


class RefreshViewTests(AIViewTestCase):
    def test_refresh_creates_insight(self):
        response = self.post("helpdesk:ai_refresh")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["insight"]["triage"]["queue_slug"], "billing")
        self.assertEqual(data["insight"]["backend"], "mock")
        self.assertEqual(self.ticket.ai_insight.urgency, "critical")

    def test_get_not_allowed(self):
        url = reverse("helpdesk:ai_refresh", kwargs={"ticket_id": self.ticket.id})
        self.assertEqual(self.client.get(url).status_code, 405)

    def test_non_staff_is_redirected(self):
        get_user(username="plain", is_staff=False)
        self.client.login(username="plain", password="password")
        response = self.post("helpdesk:ai_refresh")
        self.assertIn(response.status_code, (302, 403))

    def test_queue_permission_denied_is_json(self):
        limited = get_user(username="limited", is_staff=True)
        self.client.login(username=limited.username, password="password")
        with mock.patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            response = self.post("helpdesk:ai_refresh")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["ok"])

    def test_backend_failure_is_503(self):
        with mock.patch(
            "helpdesk.ai.triage.get_backend", side_effect=AIError("no key")
        ):
            response = self.post("helpdesk:ai_refresh")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"], "no key")

    def test_unknown_ticket_is_404_json(self):
        self.ticket.id = 9999
        response = self.post("helpdesk:ai_refresh")
        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.json()["ok"])


class ApplyViewTests(AIViewTestCase):
    def test_apply_moves_ticket_and_logs(self):
        triage.analyze_ticket(self.ticket, backend=MockBackend())
        response = self.post("helpdesk:ai_triage_apply")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["changed"])
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.queue, self.billing)
        self.assertEqual(self.ticket.priority, 1)
        followup = FollowUp.objects.get(ticket=self.ticket, title="AI triage")
        self.assertEqual(followup.user, self.staff)

    def test_apply_without_insight_is_400(self):
        response = self.post("helpdesk:ai_triage_apply")
        self.assertEqual(response.status_code, 400)


class TicketPageTests(AIViewTestCase):
    def page(self):
        return self.client.get(
            reverse("helpdesk:view", kwargs={"ticket_id": self.ticket.id})
        )

    def test_panel_before_analysis(self):
        response = self.page()
        self.assertContains(response, "AI Assistant")
        self.assertContains(response, "has not been analysed yet")
        self.assertContains(response, "ai_assistant.js")
        self.assertNotContains(response, "AI signals")

    def test_panel_with_suggestion_and_badges(self):
        triage.analyze_ticket(self.ticket, backend=MockBackend())
        response = self.page()
        self.assertContains(response, "Apply suggestion")
        self.assertContains(response, "<strong>Billing</strong>", html=False)
        self.assertContains(response, "AI signals")
        self.assertContains(response, "critical")
        self.assertContains(response, "bg-danger-subtle")

    def test_panel_after_apply(self):
        insight = triage.analyze_ticket(self.ticket, backend=MockBackend())
        triage.apply_triage(insight, force=True)
        response = self.page()
        self.assertNotContains(response, "Apply suggestion")
        self.assertContains(response, "Applied:")

    def test_panel_hidden_when_disabled(self):
        with mock.patch.object(helpdesk_settings, "HELPDESK_AI_ENABLED", False):
            response = self.page()
            self.assertNotContains(response, "AI Assistant")
            self.assertNotContains(response, "ai_assistant.js")

    def test_urls_absent_when_disabled(self):
        with mock.patch.object(helpdesk_settings, "HELPDESK_AI_ENABLED", False):
            reload_urlconf()
            try:
                url = f"/ai/tickets/{self.ticket.id}/refresh/"
                response = self.client.post(url)
                self.assertEqual(response.status_code, 404)
            finally:
                pass
        reload_urlconf()
