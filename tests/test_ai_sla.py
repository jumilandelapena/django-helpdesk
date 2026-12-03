from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from helpdesk.ai import sla
from helpdesk.ai.client import MockBackend
from helpdesk.models import FollowUp, Queue, Ticket

User = get_user_model()

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def make_ticket(queue, **kwargs):
    defaults = {
        "title": "t",
        "description": "d",
        "priority": 3,
        "status": Ticket.OPEN_STATUS,
    }
    defaults.update(kwargs)
    ticket = Ticket.objects.create(queue=queue, **defaults)
    # ``created`` is auto_now_add; set it explicitly afterwards.
    created = kwargs.get("created")
    if created is not None:
        Ticket.objects.filter(pk=ticket.pk).update(created=created)
        ticket.refresh_from_db()
    return ticket


class ScoreTicketTests(TestCase):
    def setUp(self):
        self.queue = Queue.objects.create(title="Support", slug="support")
        self.agent = User.objects.create_user("agent", "a@example.com", "pw")

    def test_fresh_assigned_ticket_scores_low(self):
        ticket = make_ticket(
            self.queue, created=NOW - timedelta(hours=1), assigned_to=self.agent
        )
        score, band, reasons = sla.score_ticket(ticket, now=NOW, last_activity=NOW)
        self.assertEqual(score, 5)
        self.assertEqual(band, "low")
        self.assertEqual(reasons, [])

    def test_overdue_scores_100(self):
        ticket = make_ticket(
            self.queue,
            created=NOW - timedelta(hours=1),
            due_date=NOW - timedelta(minutes=1),
            assigned_to=self.agent,
        )
        score, band, reasons = sla.score_ticket(ticket, now=NOW, last_activity=NOW)
        self.assertEqual(score, 100)
        self.assertEqual(band, "high")
        self.assertIn("overdue", reasons)

    def test_factors_add_up_deterministically(self):
        ticket = make_ticket(
            self.queue,
            created=NOW - timedelta(days=10),
            due_date=NOW + timedelta(hours=10),
            priority=1,
        )
        score, band, reasons = sla.score_ticket(
            ticket, now=NOW, last_activity=NOW - timedelta(days=4)
        )
        # 50 due<24h + 25 critical + 10 age>7d + 15 idle>3d + 10 unassigned
        self.assertEqual(score, 100)
        self.assertEqual(band, "high")
        self.assertEqual(
            reasons,
            [
                "due within 24 hours",
                "critical priority",
                "open for more than a week",
                "no activity for 3 days",
                "unassigned",
            ],
        )

    def test_on_hold_lowers_score(self):
        ticket = make_ticket(
            self.queue,
            created=NOW - timedelta(days=1),
            due_date=NOW + timedelta(hours=2),
            priority=2,
            on_hold=True,
        )
        score, band, _ = sla.score_ticket(ticket, now=NOW, last_activity=NOW)
        # 50 + 15 + 10 unassigned - 30 on hold
        self.assertEqual(score, 45)
        self.assertEqual(band, "medium")

    def test_last_activity_read_from_followups(self):
        ticket = make_ticket(self.queue, created=NOW - timedelta(days=20))
        FollowUp.objects.create(ticket=ticket, title="x", date=NOW - timedelta(hours=1))
        _, _, reasons = sla.score_ticket(ticket, now=NOW)
        self.assertNotIn("no activity for a week", reasons)
        self.assertIn("open for more than two weeks", reasons)


class AtRiskTicketsTests(TestCase):
    def setUp(self):
        self.queue = Queue.objects.create(title="Support", slug="support")
        self.other = Queue.objects.create(title="Secret", slug="secret")
        self.overdue = make_ticket(
            self.queue,
            title="overdue",
            created=NOW - timedelta(days=1),
            due_date=NOW - timedelta(hours=1),
        )
        self.soon = make_ticket(
            self.queue,
            title="soon",
            created=NOW - timedelta(days=1),
            due_date=NOW + timedelta(hours=12),
        )
        self.calm = make_ticket(
            self.queue, title="calm", created=NOW - timedelta(hours=1)
        )
        self.closed = make_ticket(
            self.queue,
            title="closed",
            created=NOW - timedelta(days=30),
            due_date=NOW - timedelta(days=5),
            status=Ticket.CLOSED_STATUS,
        )

    def test_sorted_and_excludes_closed(self):
        rows = sla.at_risk_tickets(now=NOW)
        titles = [r["ticket"].title for r in rows]
        self.assertEqual(titles, ["overdue", "soon", "calm"])
        self.assertEqual(rows[0]["band"], "high")
        self.assertNotIn("closed", titles)

    def test_min_band_and_limit(self):
        rows = sla.at_risk_tickets(now=NOW, min_band="medium")
        self.assertEqual([r["ticket"].title for r in rows], ["overdue", "soon"])
        self.assertEqual(len(sla.at_risk_tickets(now=NOW, limit=1)), 1)

    def test_explain_uses_backend(self):
        backend = MockBackend()
        text = sla.explain_risk(self.overdue, backend=backend, now=NOW)
        self.assertIn("overdue", text)
        self.assertEqual(backend.calls[0][0], "sla_explain")


class SlaPagesTests(TestCase):
    def setUp(self):
        self.queue = Queue.objects.create(title="Support", slug="support")
        self.staff = User.objects.create_user(
            "staff", "staff@example.com", "pw", is_staff=True
        )
        self.ticket = make_ticket(
            self.queue,
            title="Very late invoice",
            created=NOW - timedelta(days=3),
            due_date=NOW - timedelta(days=1),
        )

    def test_page_requires_staff(self):
        response = self.client.get(reverse("helpdesk:ai_sla_risk"))
        self.assertIn(response.status_code, (302, 403))

    def test_page_lists_tickets(self):
        self.client.login(username="staff", password="pw")
        response = self.client.get(reverse("helpdesk:ai_sla_risk") + "?band=high")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Very late invoice")
        self.assertContains(response, "overdue")

    def test_page_ignores_bad_band(self):
        self.client.login(username="staff", password="pw")
        response = self.client.get(reverse("helpdesk:ai_sla_risk") + "?band=nope")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["band"], "low")

    def test_dashboard_widget(self):
        self.client.login(username="staff", password="pw")
        response = self.client.get(reverse("helpdesk:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ai-sla-widget"')
        self.assertContains(response, "Very late invoice")
        self.assertContains(response, reverse("helpdesk:ai_sla_risk"))

    def test_explain_endpoint_off_by_default(self):
        self.client.login(username="staff", password="pw")
        url = reverse("helpdesk:ai_sla_explain", args=[self.ticket.pk])
        self.assertEqual(self.client.post(url).status_code, 404)

    @override_settings(HELPDESK_AI_SLA_LLM_EXPLAIN=True)
    def test_explain_endpoint_when_enabled(self):
        from helpdesk import settings as helpdesk_settings

        helpdesk_settings.HELPDESK_AI_SLA_LLM_EXPLAIN = True
        try:
            self.client.login(username="staff", password="pw")
            url = reverse("helpdesk:ai_sla_explain", args=[self.ticket.pk])
            response = self.client.post(url)
            self.assertEqual(response.status_code, 200)
            self.assertIn("overdue", response.json()["explanation"])
        finally:
            helpdesk_settings.HELPDESK_AI_SLA_LLM_EXPLAIN = False
