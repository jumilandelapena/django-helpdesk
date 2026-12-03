import datetime
from datetime import UTC, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse

from helpdesk.ai import reports
from helpdesk.ai.client import MockBackend
from helpdesk.models import Queue, Ticket
from helpdesk.user import HelpdeskUser

User = get_user_model()

NOW = datetime.datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def spec_dict(**overrides):
    data = {
        "filters": {
            "queue_slugs": [],
            "statuses": [],
            "priorities": [],
            "created_from": None,
            "created_to": None,
            "overdue": False,
            "assigned": "any",
        },
        "group_by": "queue",
        "metric": "count",
        "explanation": "test",
    }
    for key, value in overrides.items():
        if key in data["filters"]:
            data["filters"][key] = value
        else:
            data[key] = value
    return data


def make_ticket(queue, created, **kwargs):
    defaults = {"title": "t", "description": "d", "priority": 3}
    defaults.update(kwargs)
    ticket = Ticket.objects.create(queue=queue, **defaults)
    Ticket.objects.filter(pk=ticket.pk).update(
        created=created, modified=kwargs.get("modified", created)
    )
    ticket.refresh_from_db()
    return ticket


class ReportSpecTests(TestCase):
    def test_valid_spec(self):
        spec = reports.ReportSpec.from_dict(
            spec_dict(queue_slugs=["billing"], created_from="2026-11-01"),
            ["billing", "it"],
        )
        self.assertEqual(spec.filters["queue_slugs"], ["billing"])
        self.assertEqual(spec.filters["created_from"], datetime.date(2026, 11, 1))
        self.assertEqual(spec.as_dict()["filters"]["created_from"], "2026-11-01")

    def test_rejects_unknown_key(self):
        data = spec_dict()
        data["sql"] = "DROP TABLE"
        with self.assertRaises(reports.ReportSpecError):
            reports.ReportSpec.from_dict(data, ["billing"])

    def test_rejects_bad_enum(self):
        with self.assertRaises(reports.ReportSpecError):
            reports.ReportSpec.from_dict(spec_dict(group_by="customer"), ["billing"])
        with self.assertRaises(reports.ReportSpecError):
            reports.ReportSpec.from_dict(spec_dict(statuses=["lost"]), ["billing"])

    def test_rejects_inaccessible_queue(self):
        with self.assertRaises(reports.ReportSpecError):
            reports.ReportSpec.from_dict(spec_dict(queue_slugs=["secret"]), ["billing"])

    def test_rejects_bad_dates(self):
        with self.assertRaises(reports.ReportSpecError):
            reports.ReportSpec.from_dict(spec_dict(created_from="yesterday"), [])
        with self.assertRaises(reports.ReportSpecError):
            reports.ReportSpec.from_dict(
                spec_dict(created_from="2026-12-01", created_to="2026-11-01"), []
            )
        with self.assertRaises(reports.ReportSpecError):
            reports.ReportSpec.from_dict(
                spec_dict(created_from="2020-01-01", created_to="2026-01-01"), []
            )


class RunReportTests(TestCase):
    def setUp(self):
        self.billing = Queue.objects.create(title="Billing", slug="billing")
        self.it = Queue.objects.create(title="IT", slug="it")
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw")
        self.huser = HelpdeskUser(self.admin)
        self.agent = User.objects.create_user("agent", "g@example.com", "pw")
        make_ticket(self.billing, NOW - timedelta(days=2), priority=1)
        make_ticket(
            self.billing,
            NOW - timedelta(days=3),
            due_date=NOW - timedelta(days=1),
            assigned_to=self.agent,
        )
        make_ticket(
            self.billing,
            NOW - timedelta(days=40),
            status=Ticket.CLOSED_STATUS,
            modified=NOW - timedelta(days=39),
        )
        make_ticket(self.it, NOW - timedelta(days=1), due_date=NOW - timedelta(hours=1))
        make_ticket(
            self.it,
            NOW - timedelta(days=10),
            status=Ticket.RESOLVED_STATUS,
            modified=NOW - timedelta(days=9, hours=12),
        )

    def run_spec(self, **overrides):
        spec = reports.ReportSpec.from_dict(spec_dict(**overrides), ["billing", "it"])
        return reports.run_report_spec(spec, self.huser, now=NOW)

    def test_count_by_queue(self):
        result = self.run_spec()
        self.assertEqual(result["rows"], [("Billing", 3), ("IT", 2)])
        self.assertEqual(result["total"], 5)
        self.assertEqual(result["chart_data"]["labels"], ["Billing", "IT"])
        self.assertEqual(result["chart_data"]["datasets"][0]["data"], [3, 2])
        self.assertEqual(result["chart_data"]["charttype"], "bar")

    def test_overdue_filter_and_queue(self):
        result = self.run_spec(queue_slugs=["billing"], overdue=True, group_by="none")
        self.assertEqual(result["rows"], [("All tickets", 1)])

    def test_overdue_count_metric(self):
        result = self.run_spec(metric="overdue_count")
        self.assertEqual(result["rows"], [("Billing", 1), ("IT", 1)])

    def test_date_range_and_status(self):
        result = self.run_spec(
            created_from=(NOW - timedelta(days=7)).date().isoformat(),
            created_to=NOW.date().isoformat(),
            statuses=["open", "reopened"],
            group_by="priority",
        )
        self.assertEqual(result["rows"], [("1. Critical", 1), ("3. Normal", 2)])

    def test_assigned_and_group_by_agent(self):
        result = self.run_spec(assigned="assigned", group_by="assigned_to")
        self.assertEqual(result["rows"], [("agent", 1)])
        result = self.run_spec(assigned="unassigned", group_by="none")
        self.assertEqual(result["total"], 4)

    def test_avg_resolution_hours(self):
        result = self.run_spec(metric="avg_resolution_hours")
        self.assertEqual(result["rows"], [("Billing", 24.0), ("IT", 12.0)])
        self.assertEqual(result["headings"][1], "Average hours to resolve")

    def test_group_by_month_is_line_chart(self):
        result = self.run_spec(group_by="month")
        self.assertEqual(result["chart_data"]["charttype"], "line")
        self.assertEqual(sum(v for _, v in result["rows"]), 5)

    @override_settings(HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION=True)
    def test_queue_permissions_limit_results(self):
        from helpdesk import settings as helpdesk_settings

        helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = True
        try:
            staff = User.objects.create_user(
                "limited", "l@example.com", "pw", is_staff=True
            )
            staff.user_permissions.add(
                Permission.objects.get(
                    codename=self.billing.permission_name.split(".")[-1]
                )
            )
            staff = User.objects.get(pk=staff.pk)
            huser = HelpdeskUser(staff)
            self.assertEqual([q.slug for q in huser.get_queues()], ["billing"])
            backend = MockBackend()
            result = reports.ask("tickets by queue", huser, backend=backend, now=NOW)
            self.assertEqual(result["rows"], [("Billing", 3)])
            with self.assertRaises(reports.ReportSpecError):
                reports.ReportSpec.from_dict(spec_dict(queue_slugs=["it"]), ["billing"])
        finally:
            helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = False


class MockParserTests(TestCase):
    def setUp(self):
        self.billing = Queue.objects.create(title="Billing", slug="billing")
        self.it = Queue.objects.create(title="IT Support", slug="it")
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw")
        self.huser = HelpdeskUser(self.admin)
        make_ticket(
            self.billing, NOW - timedelta(days=2), due_date=NOW - timedelta(days=1)
        )
        make_ticket(
            self.billing, NOW - timedelta(days=20), due_date=NOW - timedelta(days=1)
        )

    def test_billing_late_last_week(self):
        backend = MockBackend()
        result = reports.ask(
            "How many billing tickets were late last week?",
            self.huser,
            backend=backend,
            now=NOW,
        )
        spec = result["spec"]
        self.assertEqual(spec["filters"]["queue_slugs"], ["billing"])
        self.assertTrue(spec["filters"]["overdue"])
        self.assertEqual(spec["filters"]["created_from"], "2026-11-26")
        self.assertEqual(spec["filters"]["created_to"], "2026-12-03")
        self.assertEqual(spec["metric"], "count")
        self.assertEqual(result["total"], 1)
        self.assertIn("mock backend", result["explanation"])
        self.assertEqual(backend.calls[0][0], "report")

    def test_resolution_time_by_queue(self):
        result = reports.ask(
            "How long does it take to resolve tickets, by queue?",
            self.huser,
            backend=MockBackend(),
            now=NOW,
        )
        self.assertEqual(result["spec"]["metric"], "avg_resolution_hours")
        self.assertEqual(result["spec"]["group_by"], "queue")


class ReportPageTests(TestCase):
    def setUp(self):
        self.billing = Queue.objects.create(title="Billing", slug="billing")
        self.staff = User.objects.create_user(
            "staff", "s@example.com", "pw", is_staff=True
        )
        make_ticket(
            self.billing, NOW - timedelta(days=2), due_date=NOW - timedelta(days=1)
        )
        self.url = reverse("helpdesk:ai_report")

    def test_requires_staff(self):
        self.assertIn(self.client.get(self.url).status_code, (302, 403))

    def test_form_only(self):
        self.client.login(username="staff", password="pw")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ai-report"')
        self.assertNotContains(response, 'id="ai-report-result"')

    def test_runs_question(self):
        self.client.login(username="staff", password="pw")
        response = self.client.get(self.url, {"q": "overdue billing tickets"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ai-report-result"')
        self.assertContains(response, 'id="chartData"')
        self.assertEqual(
            response.context["result"]["spec"]["filters"]["queue_slugs"], ["billing"]
        )
        self.assertIn('"billing"', response.context["spec_json"])
        self.assertContains(response, "mock backend")

    def test_report_index_has_ask_box(self):
        self.client.login(username="staff", password="pw")
        response = self.client.get(reverse("helpdesk:report_index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ai-report-ask"')
        self.assertContains(response, self.url)

    def test_bad_spec_shows_error_not_500(self):
        from unittest import mock

        self.client.login(username="staff", password="pw")
        bad = spec_dict(group_by="customer")
        with mock.patch.object(MockBackend, "_json_report", return_value=bad):
            response = self.client.get(self.url, {"q": "tickets by customer"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ai-report-error"')
