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


def thread_text(ticket, limit=10, max_chars=8000):
    """Chronological transcript of the ticket for summaries and replies.

    Returns ``(text, followup_count)``. Only the last ``limit`` follow-ups
    with a comment are included, oldest first.
    """
    followups = list(ticket.followup_set.order_by("date"))
    with_comment = [f for f in followups if (f.comment or "").strip()]
    lines = [
        f"Ticket #{ticket.pk}: {ticket.title}",
        f"Queue: {ticket.queue.title}. Status: {ticket.get_status_display()}.",
        f"Customer: {ticket.submitter_email or 'unknown'}",
        "",
        "Original description:",
        (ticket.description or "").strip(),
        "",
    ]
    for followup in with_comment[-limit:]:
        if followup.user is None:
            who = "Customer"
        elif followup.user.is_staff:
            who = f"Agent {followup.user.get_full_name() or followup.user.username}"
        else:
            who = f"User {followup.user.username}"
        visibility = "" if followup.public else " (internal note)"
        stamp = followup.date.strftime("%Y-%m-%d %H:%M")
        lines.append(f"[{stamp}] {who}{visibility}:")
        lines.append(followup.comment.strip())
        lines.append("")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[-max_chars:]
    return text, len(followups)


SUMMARY_SYSTEM = """You summarise helpdesk tickets for a support agent who has not read them.
Given the ticket transcript, answer with:
- summary: one paragraph (max 120 words) in plain language: what the
  customer wants, what has been tried, and where things stand now.
- open_questions: up to three questions still unanswered, as short strings.
  Empty list if none.
- next_action: the single most useful next step for the agent, one sentence.
Do not invent facts. Internal notes are not visible to the customer.
Answer only with the JSON object."""


def summary_user(ticket):
    text, count = thread_text(ticket)
    return text, count


REPLY_SYSTEM = """You draft replies for a helpdesk agent. You receive the ticket transcript,
optional knowledge-base material, the required tone and optional
instructions from the agent.

Write the reply the agent will send to the customer:
- Address the customer, answer what they asked, and say clearly what
  happens next. Use the knowledge-base material when it fits and do not
  invent policies, prices or dates.
- Keep it short (under 180 words), plain text with blank lines between
  paragraphs, no subject line, no markdown headings.
- Sign off as "{signature}".
Answer only with the reply text."""


def reply_user(ticket, tone, instructions="", kb_items=(), agent_name=""):
    text, _ = thread_text(ticket)
    parts = [f"Tone: {tone}."]
    if agent_name:
        parts.append(f"Agent name: {agent_name}.")
    if kb_items:
        parts.append("Knowledge-base material that may help:")
        for item in kb_items:
            parts.append(f"## {item.title}\n{item.answer.strip()[:1500]}")
    if instructions.strip():
        parts.append(f"Agent instructions: {instructions.strip()[:1000]}")
    parts.append("")
    parts.append("Transcript:")
    parts.append(text)
    return "\n".join(parts)


TRANSLATE_SYSTEM = """You translate helpdesk messages. Translate the text into the requested
language, keeping the meaning, tone, formatting (markdown, line breaks, lists)
and any ticket numbers, URLs, names and code unchanged. If the text is already
in that language, return it unchanged.
Answer with:
- text: the translation.
- source_language: the two-letter code of the original language.
Answer only with the JSON object."""


def translate_user(text, language):
    return f"Target language: {language}\n\nText:\n{text[:12000]}"


SLA_SYSTEM = """You help a support team lead understand why a ticket is at risk of missing
its deadline. You receive the ticket, its computed risk score and the factors
behind it. Write two or three plain sentences: why it scores that way and the
one action most likely to reduce the risk. No preamble."""


def sla_user(ticket, score, band, reasons):
    return "\n".join(
        [
            f"Ticket #{ticket.pk}: {ticket.title}",
            f"Queue: {ticket.queue.title}. Priority: {ticket.priority}.",
            f"Assigned to: {ticket.assigned_to or 'nobody'}.",
            f"Due: {ticket.due_date or 'no due date'}. Created: {ticket.created:%Y-%m-%d}.",
            f"Risk score: {score}/100 ({band}). Factors: {', '.join(reasons) or 'none'}.",
            "",
            "Description:",
            (ticket.description or "")[:1500],
        ]
    )


REPORT_SYSTEM = """You turn a question about helpdesk tickets into a report specification.
You never write SQL. Fill the JSON form:
- filters.queue_slugs: only slugs from the list given; empty means all.
- filters.statuses: subset of open, reopened, resolved, closed, duplicate;
  empty means all. "Open tickets" means open and reopened.
- filters.priorities: 1 (critical) to 5 (very low); empty means all.
- filters.created_from / created_to: ISO dates (YYYY-MM-DD) or null. Use
  the current date given to resolve "last week", "this month" and so on.
- filters.overdue: true to keep only tickets past their due date ("late",
  "overdue", "missed SLA").
- filters.assigned: any, assigned or unassigned.
- group_by: queue, status, priority, assigned_to, week, month or none.
- metric: count, overdue_count or avg_resolution_hours.
- explanation: one sentence in plain English saying what the report shows,
  including the dates you chose.
Answer only with the JSON object."""


def report_user(question, queues, today):
    queue_lines = "\n".join(f"- {q['slug']}: {q['title']}" for q in queues)
    return (
        f"Today is {today:%Y-%m-%d} ({today:%A}).\n\n"
        f"Queues:\n{queue_lines}\n\n"
        f"Question: {question[:500]}"
    )


KB_SYSTEM = """You answer customer questions for a helpdesk using ONLY the knowledge-base
articles provided. If the articles do not cover the question, say so in one
sentence and set can_resolve to false; never guess.

Answer with:
- answer: a short, direct answer in plain language (max 120 words). Mention
  which article it comes from by title. Empty string if nothing applies.
- kb_item_ids: ids of the articles you actually used (may be empty).
- can_resolve: true only if the customer can solve the problem with this
  answer and does not need a ticket.
- confidence: 0 to 1.
Answer only with the JSON object."""


def kb_user(question, items):
    parts = ["Articles:"]
    for item in items:
        parts.append(f"[id {item.pk}] {item.title}")
        if item.question.strip():
            parts.append(f"Q: {item.question.strip()[:500]}")
        parts.append(item.answer.strip()[:2500])
        parts.append("")
    parts.append("Customer question:")
    parts.append(question[:3000])
    return "\n".join(parts)
