"""URLs for the AI assistant, mounted at ``ai/`` by ``helpdesk.urls`` when
``HELPDESK_AI_ENABLED`` is set. Per-feature flags gate each route."""

from django.urls import path

from helpdesk import settings as helpdesk_settings

from . import views

urlpatterns = [
    path("tickets/<int:ticket_id>/refresh/", views.ticket_refresh, name="ai_refresh"),
]

if helpdesk_settings.HELPDESK_AI_TRIAGE_ENABLED:
    urlpatterns += [
        path(
            "tickets/<int:ticket_id>/triage/apply/",
            views.triage_apply,
            name="ai_triage_apply",
        ),
    ]

if helpdesk_settings.HELPDESK_AI_SUMMARY_ENABLED:
    urlpatterns += [
        path(
            "tickets/<int:ticket_id>/summary/",
            views.ticket_summary,
            name="ai_summary",
        ),
    ]

if helpdesk_settings.HELPDESK_AI_REPLY_ENABLED:
    urlpatterns += [
        path(
            "tickets/<int:ticket_id>/reply-draft/",
            views.reply_draft,
            name="ai_reply_draft",
        ),
    ]

if helpdesk_settings.HELPDESK_AI_KB_ENABLED:
    urlpatterns += [path("kb-suggest/", views.kb_suggest, name="ai_kb_suggest")]

if helpdesk_settings.HELPDESK_AI_SIMILAR_ENABLED:
    urlpatterns += [
        path(
            "tickets/<int:ticket_id>/similar/",
            views.similar_tickets,
            name="ai_similar",
        ),
    ]

if helpdesk_settings.HELPDESK_AI_TRANSLATE_ENABLED:
    urlpatterns += [
        path(
            "followups/<int:followup_id>/translate/",
            views.followup_translate,
            name="ai_translate",
        ),
    ]

if helpdesk_settings.HELPDESK_AI_SLA_ENABLED:
    urlpatterns += [
        path("sla-risk/", views.sla_risk, name="ai_sla_risk"),
        path(
            "tickets/<int:ticket_id>/sla-explain/",
            views.sla_explain,
            name="ai_sla_explain",
        ),
    ]

if helpdesk_settings.HELPDESK_AI_REPORTS_ENABLED:
    urlpatterns += [path("reports/", views.nl_report, name="ai_report")]
