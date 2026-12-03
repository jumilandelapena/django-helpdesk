"""Natural-language reports, safely.

The model never writes SQL. It fills a small specification (filters, one
group-by, one metric) which ``ReportSpec`` validates against allow-lists and
the user's queue permissions, and ``run_report_spec`` executes with the ORM.
"""

import datetime
from collections import defaultdict

from django.db.models import Count, Q
from django.db.models.functions import TruncMonth, TruncWeek
from django.utils import timezone
from django.utils.translation import gettext as _

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Ticket

from . import prompts, schemas
from .client import get_backend

MAX_RANGE = datetime.timedelta(days=731)

STATUS_IDS = {
    "open": helpdesk_settings.OPEN_STATUS,
    "reopened": helpdesk_settings.REOPENED_STATUS,
    "resolved": helpdesk_settings.RESOLVED_STATUS,
    "closed": helpdesk_settings.CLOSED_STATUS,
    "duplicate": helpdesk_settings.DUPLICATE_STATUS,
}

METRIC_LABELS = {
    "count": _("Number of tickets"),
    "overdue_count": _("Number of overdue tickets"),
    "avg_resolution_hours": _("Average hours to resolve"),
}

GROUP_LABELS = {
    "queue": _("Queue"),
    "status": _("Status"),
    "priority": _("Priority"),
    "assigned_to": _("Assigned to"),
    "week": _("Week"),
    "month": _("Month"),
    "none": _("All tickets"),
}


class ReportSpecError(ValueError):
    """The specification is not acceptable (bad shape, dates, permissions)."""


def _parse_date(value, name):
    if value in (None, ""):
        return None
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise ReportSpecError(f"{name}: not a date (YYYY-MM-DD)") from exc


class ReportSpec:
    """A validated report request."""

    def __init__(self, filters, group_by, metric, explanation):
        self.filters = filters
        self.group_by = group_by
        self.metric = metric
        self.explanation = explanation

    @classmethod
    def from_dict(cls, data, allowed_queue_slugs):
        """Validate ``data`` (whatever the backend returned) and build a spec.

        Every check here is a security boundary: unknown keys, values outside
        the enums, queues the caller may not see and silly date ranges are all
        rejected with ``ReportSpecError``.
        """
        allowed = list(allowed_queue_slugs)
        try:
            schemas.validate(data, schemas.report_schema(allowed))
        except schemas.SchemaError as exc:
            raise ReportSpecError(str(exc)) from exc
        f = dict(data["filters"])
        for slug in f["queue_slugs"]:
            if slug not in allowed:  # belt and braces; the enum already says so
                raise ReportSpecError(f"queue {slug!r} is not accessible")
        f["queue_slugs"] = list(dict.fromkeys(f["queue_slugs"]))
        f["statuses"] = list(dict.fromkeys(f["statuses"]))
        f["priorities"] = sorted(set(f["priorities"]))
        f["created_from"] = _parse_date(f["created_from"], "created_from")
        f["created_to"] = _parse_date(f["created_to"], "created_to")
        if f["created_from"] and f["created_to"]:
            if f["created_from"] > f["created_to"]:
                raise ReportSpecError("created_from is after created_to")
            if f["created_to"] - f["created_from"] > MAX_RANGE:
                raise ReportSpecError("date range longer than two years")
        return cls(f, data["group_by"], data["metric"], data["explanation"].strip())

    def as_dict(self):
        f = dict(self.filters)
        for key in ("created_from", "created_to"):
            f[key] = f[key].isoformat() if f[key] else None
        return {
            "filters": f,
            "group_by": self.group_by,
            "metric": self.metric,
            "explanation": self.explanation,
        }


def _aware(day, end=False):
    dt = datetime.datetime.combine(day, datetime.time.min)
    if end:
        dt += datetime.timedelta(days=1)
    return timezone.make_aware(dt, timezone.get_current_timezone())


def _queryset(spec, huser, now):
    qs = Ticket.objects.filter(huser.accessible_tickets_q()).select_related(
        "queue", "assigned_to"
    )
    f = spec.filters
    if f["queue_slugs"]:
        qs = qs.filter(queue__slug__in=f["queue_slugs"])
    if f["statuses"]:
        qs = qs.filter(status__in=[STATUS_IDS[s] for s in f["statuses"]])
    if f["priorities"]:
        qs = qs.filter(priority__in=f["priorities"])
    if f["created_from"]:
        qs = qs.filter(created__gte=_aware(f["created_from"]))
    if f["created_to"]:
        qs = qs.filter(created__lt=_aware(f["created_to"], end=True))
    if f["overdue"]:
        qs = qs.filter(due_date__lt=now, status__in=Ticket.OPEN_STATUSES)
    if f["assigned"] == "assigned":
        qs = qs.filter(assigned_to__isnull=False)
    elif f["assigned"] == "unassigned":
        qs = qs.filter(assigned_to__isnull=True)
    return qs


def _group_expression(group_by):
    return {
        "queue": "queue__title",
        "status": "status",
        "priority": "priority",
        "assigned_to": "assigned_to__username",
        "week": TruncWeek("created"),
        "month": TruncMonth("created"),
    }[group_by]


def _group_label(group_by, value):
    if value is None:
        return _("Unassigned") if group_by == "assigned_to" else _("(none)")
    if group_by == "status":
        return str(dict(Ticket.STATUS_CHOICES).get(value, value))
    if group_by == "priority":
        return str(dict(Ticket.PRIORITY_CHOICES).get(value, value))
    if group_by == "week":
        return value.strftime("%Y-%m-%d")
    if group_by == "month":
        return value.strftime("%Y-%m")
    return str(value)


def run_report_spec(spec, huser, now=None):
    """Execute a validated spec. Returns headings, rows, total and chart data
    in the shape ``report_output.js`` already understands."""
    now = now or timezone.now()
    qs = _queryset(spec, huser, now)
    overdue_q = Q(due_date__lt=now, status__in=Ticket.OPEN_STATUSES)

    if spec.group_by == "none":
        groups = [(None, qs)]
    else:
        groups = None

    rows = []
    if spec.metric in ("count", "overdue_count"):
        aggregate = (
            Count("id") if spec.metric == "count" else Count("id", filter=overdue_q)
        )
        if groups:
            rows = [(GROUP_LABELS["none"], qs.aggregate(v=aggregate)["v"])]
        else:
            expr = _group_expression(spec.group_by)
            grouped = (
                qs.annotate(g=expr).values("g").annotate(v=aggregate).order_by("g")
                if not isinstance(expr, str)
                else qs.values(expr).annotate(v=aggregate).order_by(expr)
            )
            key = "g" if not isinstance(expr, str) else expr
            rows = [(_group_label(spec.group_by, r[key]), r["v"]) for r in grouped]
        total = sum(v for _, v in rows)
    else:  # avg_resolution_hours, computed in Python from modified - created
        done = qs.filter(status__in=[Ticket.RESOLVED_STATUS, Ticket.CLOSED_STATUS])
        if spec.group_by == "none":
            buckets = defaultdict(list)
            for t in done.only("created", "modified")[:20000]:
                buckets[None].append((t.modified - t.created).total_seconds())
        else:
            expr = _group_expression(spec.group_by)
            buckets = defaultdict(list)
            if isinstance(expr, str):
                items = done.values_list(expr, "created", "modified")[:20000]
            else:
                items = done.annotate(g=expr).values_list("g", "created", "modified")[
                    :20000
                ]
            for g, created, modified in items:
                buckets[g].append((modified - created).total_seconds())
        rows = [
            (
                GROUP_LABELS["none"]
                if g is None and spec.group_by == "none"
                else _group_label(spec.group_by, g),
                round(sum(v) / len(v) / 3600, 1),
            )
            for g, v in sorted(buckets.items(), key=lambda kv: str(kv[0]))
            if v
        ]
        total = round(sum(v for _, v in rows) / len(rows), 1) if rows else 0

    y_label = str(METRIC_LABELS[spec.metric])
    return {
        "headings": [str(GROUP_LABELS[spec.group_by]), y_label],
        "rows": rows,
        "total": total,
        "chart_data": {
            "labels": [label for label, _v in rows],
            "datasets": [{"label": y_label, "data": [v for _l, v in rows]}],
            "charttype": "line" if spec.group_by in ("week", "month") else "bar",
            "y_label": y_label,
        },
    }


def ask(question, huser, backend=None, now=None):
    """Question in, validated spec and results out.

    Raises ``AIError`` (backend) or ``ReportSpecError`` (bad spec).
    """
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    queues = [{"slug": q.slug, "title": q.title} for q in huser.get_queues()]
    slugs = [q["slug"] for q in queues]
    backend = backend or get_backend()
    data = backend.complete_json(
        "report",
        prompts.REPORT_SYSTEM,
        prompts.report_user(question, queues, today),
        schemas.report_schema(slugs),
        context={"question": question, "queues": queues, "today": today},
        max_tokens=600,
    )
    spec = ReportSpec.from_dict(data, slugs)
    result = run_report_spec(spec, huser, now=now)
    result["spec"] = spec.as_dict()
    result["explanation"] = spec.explanation
    return result
