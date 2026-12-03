"""Signal receivers. Loaded from ``HelpdeskConfig.ready()``.

They never raise: a failing AI call must not break ticket creation.
"""

import logging

from django.dispatch import receiver

from helpdesk import settings as helpdesk_settings
from helpdesk.signals import new_ticket_done, update_ticket_done

logger = logging.getLogger(__name__)


def _enabled():
    return (
        helpdesk_settings.HELPDESK_AI_ENABLED
        and helpdesk_settings.HELPDESK_AI_PROCESS_ON_CREATE
    )


@receiver(new_ticket_done, dispatch_uid="helpdesk_ai_new_ticket")
def ai_new_ticket_receiver(sender, ticket, **kwargs):
    if not _enabled():
        return
    from .triage import process_new_ticket

    try:
        process_new_ticket(ticket)
    except Exception:
        logger.exception("AI processing failed for ticket %s", ticket.pk)


@receiver(update_ticket_done, dispatch_uid="helpdesk_ai_update_ticket")
def ai_update_ticket_receiver(sender, followup, **kwargs):
    """Keep the ticket embedding fresh. Local only, no API call."""
    if not _enabled() or not helpdesk_settings.HELPDESK_AI_SIMILAR_ENABLED:
        return
    from .similar import index_ticket

    try:
        index_ticket(followup.ticket)
    except Exception:
        logger.exception("AI indexing failed for ticket %s", followup.ticket_id)
