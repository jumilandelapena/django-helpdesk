from typing import ClassVar
from unittest import mock

from django.test import TestCase

from helpdesk import settings as helpdesk_settings
from helpdesk.ai import triage
from helpdesk.ai.client import AIError, MockBackend
from helpdesk.ai.models import AIEmbedding, TicketAIInsight
from helpdesk.forms import TicketForm
from helpdesk.models import FollowUp, Queue, Ticket

from .helpers import get_staff_user

URGENT_BILLING = (
    "Your system charged my invoice twice and the site is down, this is urgent!"
)


class TriageTestCase(TestCase):
    fixtures: ClassVar[list] = ["emailtemplate.json"]

    def setUp(self):
        self.general = Queue.objects.create(title="General", slug="general")
        self.billing = Queue.objects.create(title="Billing", slug="billing")
        self.backend = MockBackend()

    def ticket(self, description=URGENT_BILLING, queue=None):
        return Ticket.objects.create(
            title="Help",
            description=description,
            queue=queue or self.general,
            submitter_email="c@example.com",
        )


class AnalyzeTicketTests(TriageTestCase):
    def test_stores_insight(self):
        insight = triage.analyze_ticket(self.ticket(), backend=self.backend)
        self.assertEqual(insight.triage["queue_slug"], "billing")
        self.assertEqual(insight.triage["priority"], 1)
        self.assertFalse(insight.triage["applied"])
        self.assertEqual(insight.urgency, "critical")
        self.assertIn("billing", insight.tags)
        self.assertEqual(insight.backend, "mock")
        self.assertEqual(insight.error, "")

    def test_backend_error_is_recorded_and_raised(self):
        ticket = self.ticket()
        failing = mock.MagicMock(name="mock", model_name="x")
        failing.name = "mock"
        failing.complete_json.side_effect = AIError("boom")
        with self.assertRaises(AIError):
            triage.analyze_ticket(ticket, backend=failing)
        self.assertEqual(ticket.ai_insight.error, "boom")
        self.assertEqual(ticket.ai_insight.triage, {})

    def test_tag_vocabulary_filters_tags(self):
        with mock.patch.object(
            helpdesk_settings, "HELPDESK_AI_TAG_VOCABULARY", ["bug"]
        ):
            insight = triage.analyze_ticket(self.ticket(), backend=self.backend)
        self.assertEqual(insight.tags, [])


class ApplyTriageTests(TriageTestCase):
    def test_apply_changes_queue_and_priority_and_logs_followup(self):
        ticket = self.ticket()
        insight = triage.analyze_ticket(ticket, backend=self.backend)
        self.assertTrue(triage.apply_triage(insight, user=get_staff_user()))
        ticket.refresh_from_db()
        self.assertEqual(ticket.queue, self.billing)
        self.assertEqual(ticket.priority, 1)
        self.assertTrue(ticket.ai_insight.triage["applied"])
        followup = FollowUp.objects.get(ticket=ticket, title="AI triage")
        self.assertFalse(followup.public)
        self.assertIn("General -> Billing", followup.comment)

    def test_low_confidence_is_not_applied(self):
        ticket = self.ticket()
        insight = triage.analyze_ticket(ticket, backend=self.backend)
        insight.triage["confidence"] = 0.2
        insight.save()
        self.assertFalse(triage.apply_triage(insight))
        ticket.refresh_from_db()
        self.assertEqual(ticket.queue, self.general)
        self.assertTrue(triage.apply_triage(insight, force=True))

    def test_nothing_to_change(self):
        ticket = self.ticket("just a question", queue=self.general)
        insight = triage.analyze_ticket(ticket, backend=self.backend)
        self.assertFalse(triage.apply_triage(insight, force=True))
        self.assertFalse(FollowUp.objects.filter(title="AI triage").exists())


class ReceiverTests(TriageTestCase):
    """new_ticket_done fires from TicketForm.save(); the receiver must never
    break ticket creation."""

    def submit(self):
        form = TicketForm(
            data={
                "queue": self.general.id,
                "title": "Help",
                "body": URGENT_BILLING,
                "priority": 3,
                "submitter_email": "c@example.com",
            },
            queue_choices=[(self.general.id, self.general.title)],
        )
        self.assertTrue(form.is_valid(), form.errors)
        return form.save(user=get_staff_user())

    def test_disabled_by_default_in_tests(self):
        ticket = self.submit()
        self.assertFalse(TicketAIInsight.objects.filter(ticket=ticket).exists())

    def test_suggest_mode_creates_insight_and_embedding(self):
        with mock.patch.object(
            helpdesk_settings, "HELPDESK_AI_PROCESS_ON_CREATE", True
        ):
            ticket = self.submit()
        insight = TicketAIInsight.objects.get(ticket=ticket)
        self.assertEqual(insight.triage["queue_slug"], "billing")
        ticket.refresh_from_db()
        self.assertEqual(ticket.queue, self.general)  # suggest only
        self.assertTrue(
            AIEmbedding.objects.filter(kind="ticket", object_id=ticket.pk).exists()
        )

    def test_apply_mode_moves_ticket(self):
        with (
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_PROCESS_ON_CREATE", True),
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_TRIAGE_MODE", "apply"),
        ):
            ticket = self.submit()
        ticket.refresh_from_db()
        self.assertEqual(ticket.queue, self.billing)
        self.assertEqual(ticket.priority, 1)

    def test_backend_failure_does_not_block_creation(self):
        with (
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_PROCESS_ON_CREATE", True),
            mock.patch("helpdesk.ai.triage.get_backend", side_effect=AIError("down")),
            self.assertLogs("helpdesk.ai.receivers", level="ERROR"),
        ):
            ticket = self.submit()
        self.assertIsNotNone(ticket.pk)
        self.assertFalse(TicketAIInsight.objects.filter(ticket=ticket).exists())
