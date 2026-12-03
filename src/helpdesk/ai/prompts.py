"""Prompts for the Claude API.

System prompts are static strings so the API's prompt cache can reuse them;
anything that changes per request goes in the user message, with the most
volatile part (the ticket text) last.
"""

TRIAGE_SYSTEM = """\
You triage tickets for a helpdesk. You receive the list of queues (teams),
the ticket's current queue and priority, and the ticket text.

Decide:
- queue_slug: the queue best suited to handle the ticket. Keep the current
  queue unless the text clearly belongs elsewhere.
- priority: 1 = critical (outage, data loss, many users blocked),
  2 = high (one user blocked, no workaround), 3 = normal, 4 = low (minor
  annoyance, workaround exists), 5 = very low (idea, cosmetic).
- confidence: 0 to 1, how sure you are about queue and priority together.
- reasoning: one short sentence a support agent can read.
- sentiment: the customer's tone (positive, neutral, negative).
- urgency: how fast the customer needs help (low, normal, high, critical).
- tags: up to five short lowercase tags describing product area or issue
  type. Use the allowed tag list when one is given.
Answer only with the JSON object."""


def triage_user(queues, ticket, tag_vocabulary=None):
    lines = ["Queues:"]
    for queue in queues:
        lines.append(f"- {queue['slug']}: {queue['title']}")
    if tag_vocabulary:
        lines.append("Allowed tags: " + ", ".join(tag_vocabulary))
    lines.append(f"Current queue: {ticket.queue.slug}")
    lines.append(f"Current priority: {ticket.priority}")
    lines.append("")
    lines.append(f"Ticket title: {ticket.title}")
    lines.append("Ticket description:")
    lines.append((ticket.description or "")[:6000])
    return "\n".join(lines)
