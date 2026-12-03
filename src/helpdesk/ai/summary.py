"""Thread summary: one paragraph plus open questions and a next step.

Stored on ``TicketAIInsight`` together with the follow-up count at the time,
so the UI can tell when the summary is stale.
"""

from . import prompts, schemas
from .client import get_backend
from .models import TicketAIInsight


def _last_author(ticket):
    followup = ticket.followup_set.exclude(comment="").order_by("-date").first()
    if followup is None:
        return ""
    if followup.user is None:
        return "the customer"
    return followup.user.get_full_name() or followup.user.username


def summarize_ticket(ticket, backend=None, force=False):
    """Return the insight with a fresh summary. Cached unless stale or forced."""
    insight, _ = TicketAIInsight.objects.get_or_create(ticket=ticket)
    if insight.summary and not force and not insight.summary_is_stale():
        return insight
    backend = backend or get_backend()
    text, count = prompts.summary_user(ticket)
    data = backend.complete_json(
        "summary",
        prompts.SUMMARY_SYSTEM,
        text,
        schemas.SUMMARY_SCHEMA,
        context={
            "ticket": f"#{ticket.pk}",
            "description": ticket.description,
            "followup_count": count,
            "last_author": _last_author(ticket),
            "status": ticket.get_status_display(),
        },
        max_tokens=1024,
    )
    insight.summary = data["summary"].strip()
    insight.summary_details = {
        "open_questions": [q for q in data["open_questions"] if q.strip()][:3],
        "next_action": data["next_action"].strip(),
    }
    insight.summary_followup_count = count
    insight.model_name = backend.model_name
    insight.backend = backend.name
    insight.save()
    return insight
