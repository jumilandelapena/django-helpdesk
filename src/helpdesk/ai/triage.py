"""Auto-triage: queue + priority suggestion, sentiment, urgency and tags.

One structured call produces all of it, stored on ``TicketAIInsight``.
With ``HELPDESK_AI_TRIAGE_MODE = "apply"`` confident suggestions are written
to the ticket; otherwise they are only shown to staff.
"""

import logging

from django.db import transaction
from django.utils import timezone

from helpdesk import settings as helpdesk_settings
from helpdesk.models import FollowUp, Queue, Ticket

from . import prompts, schemas
from .client import AIError, get_backend
from .models import TicketAIInsight

logger = logging.getLogger(__name__)


def _queues_for(ticket):
    queues = list(Queue.objects.order_by("title").values("slug", "title"))
    if not any(q["slug"] == ticket.queue.slug for q in queues):
        queues.append({"slug": ticket.queue.slug, "title": ticket.queue.title})
    return queues


def analyze_ticket(ticket, backend=None):
    """Run triage for ``ticket`` and store the result. Returns the insight.

    Raises ``AIError`` when the backend fails; the insight's ``error`` field
    is also updated so the UI can show "AI unavailable".
    """
    backend = backend or get_backend()
    queues = _queues_for(ticket)
    vocabulary = helpdesk_settings.HELPDESK_AI_TAG_VOCABULARY or None
    schema = schemas.triage_schema([q["slug"] for q in queues], vocabulary)
    insight, _ = TicketAIInsight.objects.get_or_create(ticket=ticket)
    try:
        data = backend.complete_json(
            "triage",
            prompts.TRIAGE_SYSTEM,
            prompts.triage_user(queues, ticket, vocabulary),
            schema,
            context={
                "queues": queues,
                "current_queue": ticket.queue.slug,
                "text": f"{ticket.title}\n{ticket.description or ''}",
            },
            max_tokens=512,
        )
    except AIError as exc:
        insight.error = str(exc)
        insight.backend = backend.name
        insight.save(update_fields=["error", "backend", "generated_at"])
        raise

    tags = [t for t in data["tags"] if not vocabulary or t in vocabulary][:5]
    confidence = max(0.0, min(1.0, float(data["confidence"])))
    insight.triage = {
        "queue_slug": data["queue_slug"],
        "priority": int(data["priority"]),
        "confidence": confidence,
        "reasoning": data["reasoning"],
        "applied": False,
    }
    insight.sentiment = {
        "sentiment": data["sentiment"],
        "urgency": data["urgency"],
        "confidence": confidence,
    }
    insight.tags = tags
    insight.model_name = backend.model_name
    insight.backend = backend.name
    insight.error = ""
    insight.save()
    return insight


def apply_triage(insight, user=None, force=False):
    """Write the suggested queue/priority to the ticket.

    Returns True when something changed. Unless ``force`` is set, the
    suggestion must meet ``HELPDESK_AI_TRIAGE_MIN_CONFIDENCE``.
    """
    triage = insight.triage
    if not triage:
        return False
    confidence = triage.get("confidence", 0)
    if not force and confidence < helpdesk_settings.HELPDESK_AI_TRIAGE_MIN_CONFIDENCE:
        return False
    ticket = insight.ticket
    changes = []
    new_queue = None
    if triage.get("queue_slug") and triage["queue_slug"] != ticket.queue.slug:
        new_queue = Queue.objects.filter(slug=triage["queue_slug"]).first()
        if new_queue is not None:
            changes.append(f"queue {ticket.queue.title} -> {new_queue.title}")
    new_priority = triage.get("priority")
    if new_priority and new_priority != ticket.priority:
        changes.append(f"priority {ticket.priority} -> {new_priority}")
    if not changes:
        return False
    with transaction.atomic():
        if new_queue is not None:
            ticket.queue = new_queue
        if new_priority:
            ticket.priority = new_priority
        ticket.save(update_fields=["queue", "priority", "modified"])
        FollowUp.objects.create(
            ticket=ticket,
            title="AI triage",
            comment=f"{triage.get('reasoning', '')} ({'; '.join(changes)})",
            public=False,
            user=user,
            date=timezone.now(),
        )
        insight.triage = {**triage, "applied": True}
        insight.save(update_fields=["triage", "generated_at"])
    return True


def process_new_ticket(ticket, backend=None):
    """What the ``new_ticket_done`` receiver and backfill command run."""
    from .similar import index_ticket

    backend = backend or get_backend()
    insight = None
    if helpdesk_settings.HELPDESK_AI_TRIAGE_ENABLED:
        insight = analyze_ticket(ticket, backend=backend)
        if helpdesk_settings.HELPDESK_AI_TRIAGE_MODE == "apply":
            apply_triage(insight)
    if helpdesk_settings.HELPDESK_AI_SIMILAR_ENABLED:
        index_ticket(ticket)
    return insight


def tickets_without_insight(queryset=None):
    queryset = queryset if queryset is not None else Ticket.objects.all()
    return queryset.filter(ai_insight__isnull=True)
