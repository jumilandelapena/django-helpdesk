"""Draft a reply to the customer. Not persisted: the agent edits and sends."""

from helpdesk import settings as helpdesk_settings

from . import prompts
from .client import get_backend


def _customer_name(ticket):
    email = ticket.submitter_email or ""
    local = email.split("@")[0]
    return local.replace(".", " ").replace("_", " ").title() if local else ""


def _kb_items(ticket):
    """Knowledge-base material to ground the draft: the item the customer
    was reading, plus the closest match by embedding when that is enabled."""
    items = []
    if ticket.kbitem_id:
        items.append(ticket.kbitem)
    if helpdesk_settings.HELPDESK_AI_KB_ENABLED:
        from .similar import similar_kbitems

        for item, _score in similar_kbitems(
            f"{ticket.title}\n{ticket.description or ''}", k=1, queue=ticket.queue
        ):
            if item not in items:
                items.append(item)
    return items


def draft_reply(ticket, user=None, instructions="", backend=None):
    backend = backend or get_backend()
    tone = helpdesk_settings.HELPDESK_AI_REPLY_TONE
    agent = ""
    if user is not None:
        agent = user.get_full_name() or user.username
    signature = agent or ticket.queue.title
    kb_items = _kb_items(ticket)
    system = prompts.REPLY_SYSTEM.format(signature=signature)
    text = backend.complete_text(
        "reply",
        system,
        prompts.reply_user(ticket, tone, instructions, kb_items, agent),
        context={
            "customer_name": _customer_name(ticket),
            "title": ticket.title,
            "instructions": instructions,
            "kb_titles": [item.title for item in kb_items],
            "signature": signature,
        },
        max_tokens=1024,
    )
    return text.strip()
