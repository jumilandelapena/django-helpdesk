from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase

from helpdesk import settings as helpdesk_settings
from helpdesk.ai.models import AIEmbedding, TicketAIInsight
from helpdesk.models import KBCategory, KBItem, Queue, Ticket


class AICommandTests(TestCase):
    def setUp(self):
        self.queue = Queue.objects.create(title="IT Support", slug="it")
        self.other = Queue.objects.create(title="General", slug="general")
        self.open_ticket = Ticket.objects.create(
            title="VPN down", description="cannot connect", queue=self.queue
        )
        self.closed = Ticket.objects.create(
            title="Old",
            description="done",
            queue=self.other,
            status=Ticket.CLOSED_STATUS,
        )
        category = KBCategory.objects.create(name="net", title="Networking", slug="net")
        self.kb = KBItem.objects.create(
            category=category, title="VPN", question="VPN?", answer="Reconnect."
        )
        KBItem.objects.create(
            category=category, title="Off", question="?", answer="x", enabled=False
        )

    def call(self, *args, **kwargs):
        out, err = StringIO(), StringIO()
        call_command(*args, stdout=out, stderr=err, **kwargs)
        return out.getvalue(), err.getvalue()

    def test_process_open_tickets_only(self):
        out, _ = self.call("ai_process_tickets")
        self.assertIn("Backend: mock", out)
        self.assertIn("Processed 1 ticket(s), 0 failed.", out)
        self.assertTrue(
            TicketAIInsight.objects.filter(ticket=self.open_ticket).exists()
        )
        self.assertFalse(TicketAIInsight.objects.filter(ticket=self.closed).exists())

    def test_all_and_queue_filter_and_force(self):
        out, _ = self.call("ai_process_tickets", all=True, queues=["general"])
        self.assertIn("Processed 1", out)
        self.assertTrue(TicketAIInsight.objects.filter(ticket=self.closed).exists())
        out, _ = self.call("ai_process_tickets", all=True)
        self.assertIn("Processed 1", out)  # closed one already has an insight
        out, _ = self.call("ai_process_tickets", all=True, force=True)
        self.assertIn("Processed 2", out)

    def test_unknown_queue(self):
        with self.assertRaises(CommandError):
            self.call("ai_process_tickets", queues=["nope"])

    def test_disabled(self):
        with (
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_ENABLED", False),
            self.assertRaises(CommandError),
        ):
            self.call("ai_process_tickets")

    def test_index_kb_tickets_and_prune(self):
        out, _ = self.call("ai_index", tickets=True)
        self.assertIn("KB items: 1 seen, 1 embedded.", out)
        self.assertIn("Tickets: 2 seen, 2 embedded.", out)
        out, _ = self.call("ai_index")
        self.assertIn("1 seen, 0 embedded", out)  # unchanged text is skipped
        out, _ = self.call("ai_index", rebuild=True)
        self.assertIn("1 seen, 1 embedded", out)
        self.closed.delete()
        out, _ = self.call("ai_index", prune=True)
        self.assertIn("Pruned 1 stale", out)
        self.assertEqual(AIEmbedding.objects.filter(kind="ticket").count(), 1)
