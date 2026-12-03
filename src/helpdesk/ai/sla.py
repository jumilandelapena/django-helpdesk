"""SLA risk: which open tickets are likely to miss their due date.

The score is computed locally from due date, priority, age, time since the
last follow-up and assignment. It costs nothing and is deterministic; the
model is only used, optionally, to explain a score in words.
"""

from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Ticket

from . import prompts
from .client import get_backend

HIGH = 70
MEDIUM = 40


def score_ticket(ticket, now=None, last_activity=None):
    """Return ``(score, band, reasons)`` for one ticket.

    ``last_activity`` may be passed in (datetime) to avoid a query per ticket.
    """
    now = now or timezone.now()
    score = 0
    reasons = []

    if ticket.due_date:
        left = ticket.due_date - now
        if left <= timedelta(0):
            score += 100
            reasons.append("overdue")
        elif left <= timedelta(hours=24):
            score += 50
            reasons.append("due within 24 hours")
        elif left <= timedelta(hours=72):
            score += 30
            reasons.append("due within 3 days")
        elif left <= timedelta(days=7):
            score += 15
            reasons.append("due within a week")

    if ticket.priority == 1:
        score += 25
        reasons.append("critical priority")
    elif ticket.priority == 2:
        score += 15
        reasons.append("high priority")
    elif ticket.priority == 3:
        score += 5

    age = now - ticket.created
    if age > timedelta(days=14):
        score += 15
        reasons.append("open for more than two weeks")
    elif age > timedelta(days=7):
        score += 10
        reasons.append("open for more than a week")
    elif age > timedelta(days=3):
        score += 5

    if last_activity is None:
        last_activity = (
            ticket.followup_set.aggregate(last=Max("date"))["last"] or ticket.created
        )
    idle = now - last_activity
    if idle > timedelta(days=7):
        score += 25
        reasons.append("no activity for a week")
    elif idle > timedelta(days=3):
        score += 15
        reasons.append("no activity for 3 days")

    if ticket.assigned_to_id is None:
        score += 10
        reasons.append("unassigned")

    if ticket.on_hold:
        score -= 30
        reasons.append("on hold")

    score = max(0, min(100, score))
    band = "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"
    return score, band, reasons


BAND_CSS = {"high": "danger", "medium": "warning", "low": "success"}


def at_risk_tickets(huser=None, limit=None, now=None, min_band="low"):
    """Open tickets scored and sorted, highest risk first.

    Returns a list of dicts: ``ticket, score, band, reasons``.
    """
    now = now or timezone.now()
    qs = (
        Ticket.objects.filter(status__in=Ticket.OPEN_STATUSES)
        .select_related("queue", "assigned_to")
        .annotate(last_activity=Max("followup__date"))
    )
    if huser is not None:
        qs = qs.filter(huser.accessible_tickets_q())
    rows = []
    for ticket in qs:
        score, band, reasons = score_ticket(
            ticket, now, ticket.last_activity or ticket.created
        )
        rows.append(
            {"ticket": ticket, "score": score, "band": band, "reasons": reasons}
        )
    order = {"high": 0, "medium": 1, "low": 2}
    rows = [r for r in rows if order[r["band"]] <= order[min_band]]
    rows.sort(key=lambda r: (-r["score"], r["ticket"].due_date or now, r["ticket"].pk))
    return rows[:limit] if limit else rows


def explain_risk(ticket, backend=None, now=None):
    """One short paragraph from the model explaining the score. Only used
    when ``HELPDESK_AI_SLA_LLM_EXPLAIN`` is on."""
    score, band, reasons = score_ticket(ticket, now)
    backend = backend or get_backend()
    return backend.complete_text(
        "sla_explain",
        prompts.SLA_SYSTEM,
        prompts.sla_user(ticket, score, band, reasons),
        context={"score": score, "band": band, "reasons": reasons},
        max_tokens=400,
    ).strip()


def sla_enabled():
    return (
        helpdesk_settings.HELPDESK_AI_ENABLED
        and helpdesk_settings.HELPDESK_AI_SLA_ENABLED
    )
