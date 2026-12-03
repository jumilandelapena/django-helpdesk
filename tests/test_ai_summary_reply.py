import json
from typing import ClassVar
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from helpdesk import settings as helpdesk_settings
from helpdesk.ai import prompts, reply, summary
from helpdesk.ai.client import MockBackend
from helpdesk.models import FollowUp, KBCategory, KBItem, Queue, Ticket

from .helpers import get_staff_user, get_user


class SummaryReplyTestCase(TestCase):
    fixtures: ClassVar[list] = ["emailtemplate.json"]

    def setUp(self):
        self.queue = Queue.objects.create(title="Billing", slug="billing")
        self.ticket = Ticket.objects.create(
            title="Charged twice",
            description="My card was charged twice for one invoice. Please fix.",
            queue=self.queue,
            submitter_email="jane.doe@example.com",
        )
        self.staff = get_staff_user()
        self.staff.first_name = "Sam"
        self.staff.save()
        FollowUp.objects.create(
            ticket=self.ticket, comment="Looking into it.", user=self.staff, public=True
        )
        FollowUp.objects.create(
            ticket=self.ticket, comment="Any update?", user=None, public=True
        )
        FollowUp.objects.create(
            ticket=self.ticket, comment="Refund pending", user=self.staff, public=False
        )
        self.backend = MockBackend()


class ThreadTextTests(SummaryReplyTestCase):
    def test_transcript_labels_and_order(self):
        text, count = prompts.thread_text(self.ticket)
        self.assertEqual(count, 3)
        self.assertIn(f"Ticket #{self.ticket.pk}: Charged twice", text)
        self.assertIn("Agent Sam:\nLooking into it.", text)
        self.assertIn("Customer:\nAny update?", text)
        self.assertIn("Agent Sam (internal note):\nRefund pending", text)
        self.assertLess(text.index("Looking into it."), text.index("Any update?"))

    def test_limit_and_truncation(self):
        text, count = prompts.thread_text(self.ticket, limit=1, max_chars=60)
        self.assertEqual(count, 3)
        self.assertLessEqual(len(text), 60)
        self.assertNotIn("Looking into it.", text)


class SummaryTests(SummaryReplyTestCase):
    def test_summary_is_stored_and_cached(self):
        insight = summary.summarize_ticket(self.ticket, backend=self.backend)
        self.assertIn("charged twice", insight.summary.lower())
        self.assertIn("3 follow-up(s)", insight.summary)
        self.assertEqual(insight.summary_followup_count, 3)
        self.assertEqual(insight.summary_details["open_questions"], [])
        self.assertFalse(insight.summary_is_stale())
        summary.summarize_ticket(self.ticket, backend=self.backend)
        self.assertEqual(len(self.backend.calls), 1)  # cache hit

    def test_new_followup_makes_summary_stale_and_regenerates(self):
        insight = summary.summarize_ticket(self.ticket, backend=self.backend)
        FollowUp.objects.create(ticket=self.ticket, comment="Done", user=self.staff)
        self.assertTrue(insight.summary_is_stale())
        insight = summary.summarize_ticket(self.ticket, backend=self.backend)
        self.assertEqual(len(self.backend.calls), 2)
        self.assertEqual(insight.summary_followup_count, 4)
        self.assertIn("4 follow-up(s)", insight.summary)

    def test_force(self):
        summary.summarize_ticket(self.ticket, backend=self.backend)
        summary.summarize_ticket(self.ticket, backend=self.backend, force=True)
        self.assertEqual(len(self.backend.calls), 2)


class ReplyTests(SummaryReplyTestCase):
    def test_draft_uses_name_title_instructions_and_signature(self):
        draft = reply.draft_reply(
            self.ticket,
            user=self.staff,
            instructions="offer a refund",
            backend=self.backend,
        )
        self.assertTrue(draft.startswith("Hi Jane Doe,"))
        self.assertIn('"Charged twice"', draft)
        self.assertIn("offer a refund", draft)
        self.assertTrue(draft.endswith("Sam"))
        task, user_message = self.backend.calls[0]
        self.assertEqual(task, "reply")
        self.assertIn("Tone: friendly and professional.", user_message)
        self.assertIn("Agent instructions: offer a refund", user_message)

    def test_kb_material_is_included(self):
        category = KBCategory.objects.create(
            name="billing", title="Billing", slug="billing", queue=self.queue
        )
        item = KBItem.objects.create(
            category=category,
            title="Double charges",
            question="Charged twice?",
            answer="We refund duplicate charges within 5 days.",
        )
        draft = reply.draft_reply(self.ticket, backend=self.backend)
        self.assertIn('"Double charges"', draft)
        self.assertIn("We refund duplicate charges", self.backend.calls[0][1])
        self.ticket.kbitem = item
        with mock.patch.object(helpdesk_settings, "HELPDESK_AI_KB_ENABLED", False):
            reply.draft_reply(self.ticket, backend=self.backend)
        self.assertIn("Double charges", self.backend.calls[1][1])


class SummaryReplyViewTests(SummaryReplyTestCase):
    def setUp(self):
        super().setUp()
        self.client.login(username=self.staff.username, password="password")

    def url(self, name):
        return reverse(name, kwargs={"ticket_id": self.ticket.id})

    def test_summary_get_then_post(self):
        response = self.client.get(self.url("helpdesk:ai_summary"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertIn("3 follow-up(s)", data["summary"])
        self.assertFalse(data["stale"])
        self.assertIn("next_action", data["summary_details"])
        response = self.client.post(self.url("helpdesk:ai_summary"))
        self.assertEqual(response.status_code, 200)

    def test_reply_draft_post(self):
        response = self.client.post(
            self.url("helpdesk:ai_reply_draft"),
            data=json.dumps({"instructions": "be brief"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        draft = response.json()["draft"]
        self.assertIn("Hi Jane Doe", draft)
        self.assertIn("be brief", draft)

    def test_reply_requires_post_and_staff(self):
        self.assertEqual(
            self.client.get(self.url("helpdesk:ai_reply_draft")).status_code, 405
        )
        get_user(username="plain")
        self.client.login(username="plain", password="password")
        response = self.client.post(self.url("helpdesk:ai_reply_draft"))
        self.assertIn(response.status_code, (302, 403))

    def test_panel_shows_summary_and_draft_controls(self):
        summary.summarize_ticket(self.ticket, backend=self.backend)
        FollowUp.objects.create(ticket=self.ticket, comment="later", user=self.staff)
        response = self.client.get(
            reverse("helpdesk:view", kwargs={"ticket_id": self.ticket.id})
        )
        self.assertContains(response, "Regenerate")
        self.assertContains(response, "3 follow-up(s)")
        self.assertContains(response, 'id="ai-summary-stale"')
        self.assertNotContains(response, 'id="ai-summary-stale" hidden')
        self.assertContains(response, "Draft reply")

    def test_panel_hides_sections_when_features_off(self):
        with (
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_SUMMARY_ENABLED", False),
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_REPLY_ENABLED", False),
        ):
            response = self.client.get(
                reverse("helpdesk:view", kwargs={"ticket_id": self.ticket.id})
            )
        self.assertNotContains(response, "Summarise thread")
        self.assertNotContains(response, "Draft reply")
