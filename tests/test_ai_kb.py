import json
from typing import ClassVar
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from helpdesk import settings as helpdesk_settings
from helpdesk.ai import kb, similar
from helpdesk.ai.client import MockBackend
from helpdesk.models import KBCategory, KBItem, Queue, Ticket
from helpdesk.user import HelpdeskUser

from .helpers import get_staff_user, get_user


class KBTestCase(TestCase):
    fixtures: ClassVar[list] = ["emailtemplate.json"]

    def setUp(self):
        self.it = Queue.objects.create(title="IT", slug="it")
        self.billing = Queue.objects.create(title="Billing", slug="billing")
        public = KBCategory.objects.create(
            name="net", title="Networking", slug="net", public=True, queue=self.it
        )
        private = KBCategory.objects.create(
            name="internal", title="Internal", slug="internal", public=False
        )
        self.vpn = KBItem.objects.create(
            category=public,
            title="VPN will not connect",
            question="The VPN client fails to connect from home.",
            answer="Restart the VPN client and reconnect. If it still fails, "
            "reset your password.",
        )
        self.printer = KBItem.objects.create(
            category=public,
            title="Printer out of toner",
            question="Printer shows toner empty.",
            answer="Order toner from the supplies portal.",
        )
        self.secret = KBItem.objects.create(
            category=private,
            title="VPN admin console",
            question="VPN connect issues for admins",
            answer="Use the admin console to reset the VPN tunnel.",
        )
        KBItem.objects.create(
            category=public,
            title="Old VPN guide",
            question="vpn connect",
            answer="obsolete",
            enabled=False,
        )
        self.backend = MockBackend()


class RetrievalTests(KBTestCase):
    def test_ranks_matching_item_first_and_skips_disabled(self):
        hits = similar.similar_kbitems("my vpn does not connect from home", k=3)
        self.assertEqual(hits[0][0], self.vpn)
        self.assertNotIn("Old VPN guide", [i.title for i, _ in hits])

    def test_queue_filter_keeps_global_and_queue_items(self):
        hits = similar.similar_kbitems("vpn connect", k=5, queue=self.billing)
        titles = [i.title for i, _ in hits]
        self.assertNotIn("VPN will not connect", titles)  # IT-only category
        self.assertIn("VPN admin console", titles)  # category without queue

    def test_private_category_hidden_from_anonymous(self):
        anonymous = HelpdeskUser(get_user(username="nobody"))
        anonymous.user.is_active = True
        hits = kb.retrieve("vpn connect issues", huser=anonymous, k=5)
        self.assertNotIn(self.secret, [i for i, _ in hits])
        staff = HelpdeskUser(get_staff_user())
        hits = kb.retrieve("vpn connect issues", huser=staff, k=5)
        self.assertIn(self.secret, [i for i, _ in hits])


class SuggestTests(KBTestCase):
    def test_short_query_makes_no_call(self):
        result = kb.suggest("vpn", backend=self.backend)
        self.assertEqual(result["items"], [])
        self.assertEqual(self.backend.calls, [])

    def test_answer_is_grounded_in_top_item(self):
        result = kb.suggest(
            "My VPN will not connect from home since yesterday", backend=self.backend
        )
        self.assertIn("VPN will not connect", result["answer"])
        self.assertEqual(result["items"][0]["id"], self.vpn.pk)
        self.assertIn(f"kbitem={self.vpn.pk}", result["items"][0]["url"])
        task, user_message = self.backend.calls[0]
        self.assertEqual(task, "kb_answer")
        self.assertIn("Restart the VPN client", user_message)

    def test_no_match_returns_empty_answer(self):
        KBItem.objects.all().delete()
        result = kb.suggest("something completely unrelated here", backend=self.backend)
        self.assertEqual(result["answer"], "")
        self.assertEqual(self.backend.calls, [])


class KBSuggestViewTests(KBTestCase):
    def post(self, **body):
        return self.client.post(
            reverse("helpdesk:ai_kb_suggest"),
            data=json.dumps(body),
            content_type="application/json",
        )

    def test_anonymous_can_ask(self):
        response = self.post(title="VPN broken", body="cannot connect from home office")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertIn("VPN will not connect", data["answer"])
        self.assertTrue(all("VPN admin" not in i["title"] for i in data["items"]))

    def test_disabled_kb_feature_is_404(self):
        with mock.patch.object(helpdesk_settings, "HELPDESK_KB_ENABLED", False):
            response = self.post(title="VPN broken", body="cannot connect from home")
        self.assertEqual(response.status_code, 404)

    def test_public_form_renders_widget(self):
        response = self.client.get(reverse("helpdesk:submit"))
        self.assertContains(response, 'id="ai-kb-suggest"')
        self.assertContains(response, "ai_kb_suggest.js")
        with mock.patch.object(helpdesk_settings, "HELPDESK_AI_KB_ENABLED", False):
            response = self.client.get(reverse("helpdesk:submit"))
        self.assertNotContains(response, 'id="ai-kb-suggest"')


class SimilarTicketTests(KBTestCase):
    def make(self, title, description, queue=None, **kwargs):
        ticket = Ticket.objects.create(
            title=title, description=description, queue=queue or self.it, **kwargs
        )
        similar.index_ticket(ticket)
        return ticket

    def setUp(self):
        super().setUp()
        self.a = self.make("VPN down", "VPN keeps disconnecting from home office")
        self.b = self.make("VPN disconnects", "home office VPN disconnecting again")
        self.c = self.make("Toner", "printer needs toner")
        self.merged = self.make(
            "VPN disconnecting", "VPN disconnecting from home", merged_to=self.a
        )

    def test_near_duplicate_ranks_first_and_merged_excluded(self):
        hits = similar.similar_tickets(self.a, k=5)
        ids = [t.pk for t, _ in hits]
        self.assertEqual(ids[0], self.b.pk)
        self.assertNotIn(self.merged.pk, ids)
        self.assertNotIn(self.a.pk, ids)

    def test_threshold_filters_unrelated(self):
        with mock.patch.object(
            helpdesk_settings, "HELPDESK_AI_SIMILARITY_THRESHOLD", 0.35
        ):
            hits = similar.similar_tickets(self.a, k=5)
        self.assertNotIn(self.c.pk, [t.pk for t, _ in hits])
        hits = similar.similar_tickets(self.a, k=5, threshold=-1)
        self.assertIn(self.c.pk, [t.pk for t, _ in hits])

    def test_endpoint_filters_by_queue_permission(self):
        self.b.queue = self.billing
        self.b.save()
        limited = get_user(username="limited", is_staff=True)
        self.client.login(username=limited.username, password="password")
        url = reverse("helpdesk:ai_similar", kwargs={"ticket_id": self.a.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.b.pk, [t["id"] for t in response.json()["tickets"]])
        with mock.patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_panel_has_similar_section(self):
        self.client.login(username=get_staff_user().username, password="password")
        response = self.client.get(
            reverse("helpdesk:view", kwargs={"ticket_id": self.a.id})
        )
        self.assertContains(response, 'id="ai-similar"')
        self.assertContains(response, f"/ai/tickets/{self.a.id}/similar/")
