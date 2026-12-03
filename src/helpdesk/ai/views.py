"""JSON endpoints and pages for the AI assistant.

Every endpoint answers JSON: ``{"ok": true, ...}`` or ``{"ok": false,
"error": "..."}`` with a matching status code (400, 403, 404, 503).
"""

import json
from functools import wraps

from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from helpdesk.decorators import helpdesk_staff_member_required
from helpdesk.models import Ticket
from helpdesk.views.staff import ticket_perm_check

from . import triage
from .client import AIError
from .models import TicketAIInsight


def json_errors(view):
    """Turn the exceptions Django would render as HTML into JSON answers."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except PermissionDenied:
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)
        except Http404:
            return JsonResponse({"ok": False, "error": "Not found"}, status=404)
        except AIError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=503)

    return wrapper


def load_ticket(request, ticket_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)
    return ticket


def json_body(request):
    if not request.body:
        return {}
    try:
        data = json.loads(request.body)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def insight_payload(insight):
    return {
        "triage": insight.triage,
        "sentiment": insight.sentiment,
        "tags": insight.tags,
        "summary": insight.summary,
        "summary_details": insight.summary_details,
        "backend": insight.backend,
        "model_name": insight.model_name,
        "error": insight.error,
        "generated_at": insight.generated_at.isoformat(),
    }


@helpdesk_staff_member_required
@require_POST
@json_errors
def ticket_refresh(request, ticket_id):
    """(Re-)run triage, sentiment and tags for one ticket."""
    ticket = load_ticket(request, ticket_id)
    insight = triage.analyze_ticket(ticket)
    return JsonResponse({"ok": True, "insight": insight_payload(insight)})


@helpdesk_staff_member_required
@require_POST
@json_errors
def triage_apply(request, ticket_id):
    """Write the stored suggestion to the ticket (staff clicked Apply)."""
    ticket = load_ticket(request, ticket_id)
    insight = TicketAIInsight.objects.filter(ticket=ticket).first()
    if insight is None or not insight.triage:
        return JsonResponse({"ok": False, "error": "No suggestion yet"}, status=400)
    changed = triage.apply_triage(insight, user=request.user, force=True)
    ticket.refresh_from_db()
    return JsonResponse(
        {
            "ok": True,
            "changed": changed,
            "queue": ticket.queue.slug,
            "priority": ticket.priority,
        }
    )
