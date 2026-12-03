"""JSON endpoints and pages for the AI assistant.

Every endpoint answers JSON: ``{"ok": true, ...}`` or ``{"ok": false,
"error": "..."}`` with a matching status code (400, 403, 404, 503).
"""

import json
from functools import wraps

from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from helpdesk import settings as helpdesk_settings
from helpdesk.decorators import helpdesk_staff_member_required
from helpdesk.models import FollowUp, Ticket, get_markdown
from helpdesk.user import HelpdeskUser, huser_from_request
from helpdesk.views.staff import ticket_perm_check

from . import kb, reply, reports, similar, sla, summary, translate, triage
from .client import AIError
from .models import TicketAIInsight

REPORT_EXAMPLES = [
    "How many billing tickets were late last week?",
    "Open tickets by priority",
    "Unassigned tickets by queue",
    "How long does it take to resolve tickets, by queue?",
    "Tickets created last month, by week",
]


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


@helpdesk_staff_member_required
@require_http_methods(["GET", "POST"])
@json_errors
def ticket_summary(request, ticket_id):
    """GET returns the cached summary (generating one if missing); POST
    regenerates it."""
    ticket = load_ticket(request, ticket_id)
    insight = summary.summarize_ticket(ticket, force=request.method == "POST")
    return JsonResponse(
        {
            "ok": True,
            "summary": insight.summary,
            "summary_details": insight.summary_details,
            "stale": insight.summary_is_stale(),
            "generated_at": insight.generated_at.isoformat(),
        }
    )


@helpdesk_staff_member_required
@require_POST
@json_errors
def reply_draft(request, ticket_id):
    """Draft a reply; the agent edits it in the respond form before sending."""
    ticket = load_ticket(request, ticket_id)
    instructions = str(json_body(request).get("instructions", ""))[:1000]
    draft = reply.draft_reply(ticket, user=request.user, instructions=instructions)
    return JsonResponse({"ok": True, "draft": draft})


@require_POST
@json_errors
def kb_suggest(request):
    """Answer a question from the knowledge base. Open to anyone who may
    read the KB (the public submit form uses it while the customer types)."""
    if not kb.kb_enabled():
        raise Http404
    body = json_body(request)
    text = f"{body.get('title', '')}\n{body.get('body', '')}"
    queue_slug = str(body.get("queue", "") or "")[:50]
    result = kb.suggest(text, queue_slug=queue_slug, huser=huser_from_request(request))
    return JsonResponse({"ok": True, **result})


@helpdesk_staff_member_required
@require_http_methods(["GET"])
@json_errors
def similar_tickets(request, ticket_id):
    """Tickets that look like this one, for duplicate spotting and merging."""
    ticket = load_ticket(request, ticket_id)
    huser = HelpdeskUser(request.user)
    hits = [
        (t, score)
        for t, score in similar.similar_tickets(ticket, k=5)
        if huser.can_access_ticket(t)
    ]
    return JsonResponse(
        {
            "ok": True,
            "tickets": [
                {
                    "id": t.pk,
                    "ticket": t.ticket,
                    "title": t.title,
                    "url": str(t.get_absolute_url()),
                    "status": t.get_status_display(),
                    "queue": t.queue.title,
                    "score": round(score, 3),
                }
                for t, score in hits
            ],
            "merge_url": reverse("helpdesk:merge_tickets"),
        }
    )


@helpdesk_staff_member_required
@require_POST
@json_errors
def followup_translate(request, followup_id):
    """Translate one follow-up into the agent's language (cached per
    language). Returns both the raw text and the safe HTML rendering."""
    followup = get_object_or_404(
        FollowUp.objects.select_related("ticket"), id=followup_id
    )
    ticket_perm_check(request, followup.ticket)
    language = str(json_body(request).get("language", "") or "")[:10]
    row = translate.translate_followup(followup, language=language or None)
    return JsonResponse(
        {
            "ok": True,
            "language": row.language,
            "source_language": row.source_language,
            "text": row.text,
            "html": get_markdown(row.text),
            "cached": False,
        }
    )


@helpdesk_staff_member_required
@require_http_methods(["GET"])
def sla_risk(request):
    """Page listing open tickets by SLA risk, highest first."""
    huser = HelpdeskUser(request.user)
    band = request.GET.get("band", "low")
    if band not in ("low", "medium", "high"):
        band = "low"
    all_rows = sla.at_risk_tickets(huser=huser)
    order = {"high": 0, "medium": 1, "low": 2}
    rows = [r for r in all_rows if order[r["band"]] <= order[band]]
    for row in rows:
        row["css"] = sla.BAND_CSS[row["band"]]
    high = sum(1 for r in all_rows if r["band"] == "high")
    medium = sum(1 for r in all_rows if r["band"] == "medium")
    return render(
        request,
        "helpdesk/ai/sla_risk.html",
        {
            "rows": rows,
            "band": band,
            "explain_enabled": helpdesk_settings.HELPDESK_AI_SLA_LLM_EXPLAIN,
            # Counts are over every open ticket, whatever band is shown.
            "counts": {
                "high": high,
                "medium_plus": high + medium,
                "all": len(all_rows),
            },
        },
    )


@helpdesk_staff_member_required
@require_http_methods(["GET"])
def nl_report(request):
    """Ask a question in plain language; see the validated spec, a table and
    a chart. The question travels in ``?q=`` so a report can be linked."""
    question = request.GET.get("q", "").strip()[:500]
    context = {"question": question, "examples": REPORT_EXAMPLES, "error": ""}
    if question:
        try:
            result = reports.ask(question, HelpdeskUser(request.user))
            context["result"] = result
            context["spec_json"] = json.dumps(result["spec"], indent=2)
        except AIError as exc:
            context["error"] = str(exc)
        except reports.ReportSpecError as exc:
            context["error"] = f"The suggested report was rejected: {exc}"
    return render(request, "helpdesk/ai/report.html", context)


@helpdesk_staff_member_required
@require_POST
@json_errors
def sla_explain(request, ticket_id):
    """Optional model explanation of a ticket's risk score."""
    if not helpdesk_settings.HELPDESK_AI_SLA_LLM_EXPLAIN:
        raise Http404
    ticket = load_ticket(request, ticket_id)
    return JsonResponse({"ok": True, "explanation": sla.explain_risk(ticket)})
