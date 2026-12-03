"""Template tags for the AI assistant.

``{% ai_sla_widget %}`` renders the dashboard's "at risk" card without the
dashboard view having to know about the AI package.
"""

from django import template

from helpdesk import settings as helpdesk_settings
from helpdesk.user import HelpdeskUser

register = template.Library()


@register.inclusion_tag("helpdesk/ai/dashboard_widget.html", takes_context=True)
def ai_sla_widget(context, limit=5):
    from helpdesk.ai import sla

    request = context.get("request")
    if not sla.sla_enabled() or request is None:
        return {"rows": []}
    rows = sla.at_risk_tickets(
        huser=HelpdeskUser(request.user), limit=limit, min_band="medium"
    )
    for row in rows:
        row["css"] = sla.BAND_CSS[row["band"]]
    return {"rows": rows, "helpdesk_settings": helpdesk_settings}
