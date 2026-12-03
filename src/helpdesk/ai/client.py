"""Backends that turn a prompt into text or JSON.

``AnthropicBackend`` calls the Claude API through the official ``anthropic``
SDK. ``MockBackend`` answers from keyword tables and never touches the
network, so the rest of the package can be exercised without a key.
"""

import datetime
import json
import logging
import re

from helpdesk import settings as helpdesk_settings

from . import schemas

logger = logging.getLogger(__name__)

try:  # optional dependency, see pyproject "ai" extra
    import anthropic
except ImportError:  # pragma: no cover - exercised when the extra is absent
    anthropic = None


class AIError(Exception):
    """The backend could not produce an answer (network, refusal, bad JSON)."""


class AIBackend:
    """Interface every backend implements."""

    name = "base"
    model_name = ""

    def complete_json(self, task, system, user, schema, context=None, max_tokens=1024):
        """Return a dict that validates against ``schema``.

        ``task`` names the feature (``"triage"``, ``"summary"`` ...). The real
        backend ignores it; the mock uses it to pick canned behaviour.
        ``context`` carries structured hints (queues, current values) for the
        mock, and is never sent to the API.
        """
        raise NotImplementedError

    def complete_text(self, task, system, user, context=None, max_tokens=2048):
        raise NotImplementedError


class AnthropicBackend(AIBackend):
    name = "anthropic"

    def __init__(self, api_key=None, model=None, timeout=None):
        if anthropic is None:  # pragma: no cover
            raise AIError("the 'anthropic' package is not installed")
        self.model_name = model or helpdesk_settings.HELPDESK_AI_MODEL
        self._client = anthropic.Anthropic(
            api_key=api_key or helpdesk_settings.HELPDESK_AI_API_KEY or None,
            timeout=timeout or helpdesk_settings.HELPDESK_AI_TIMEOUT,
            max_retries=1,
        )

    def _create(self, system, user, max_tokens, output_config):
        kwargs = {
            "model": self.model_name,
            "max_tokens": max_tokens,
            "system": [
                {
                    "type": "text",
                    "text": system,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": [{"role": "user", "content": user}],
            "output_config": output_config,
        }
        try:
            if helpdesk_settings.HELPDESK_AI_FALLBACKS:
                # Server-side fallback: if a safety classifier declines, the
                # API re-runs the request on a fallback model in the same call.
                response = self._client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                    **kwargs,
                )
            else:
                response = self._client.messages.create(**kwargs)
        except anthropic.RateLimitError as exc:
            raise AIError("rate limited by the Claude API") from exc
        except anthropic.APIStatusError as exc:
            raise AIError(f"Claude API error {exc.status_code}") from exc
        except anthropic.APIConnectionError as exc:
            raise AIError("could not reach the Claude API") from exc
        if response.stop_reason == "refusal":
            raise AIError("the model declined this request")
        if response.stop_reason == "max_tokens":
            raise AIError("the answer was cut off (max_tokens)")
        for block in response.content:
            if block.type == "text":
                return block.text
        raise AIError("the model returned no text")

    def complete_json(self, task, system, user, schema, context=None, max_tokens=1024):
        text = self._create(
            system,
            user,
            max_tokens,
            {
                "effort": "low",
                "format": {"type": "json_schema", "schema": schema},
            },
        )
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise AIError("the model returned invalid JSON") from exc
        try:
            schemas.validate(data, schema)
        except schemas.SchemaError as exc:
            raise AIError(f"the model returned an unexpected shape: {exc}") from exc
        return data

    def complete_text(self, task, system, user, context=None, max_tokens=2048):
        return self._create(system, user, max_tokens, {"effort": "low"}).strip()


# --- Mock backend ----------------------------------------------------------

# word -> queue hint. Matched against queue slugs and titles too.
_QUEUE_HINTS = {
    "billing": ("invoice", "refund", "charge", "payment", "bill", "price"),
    "it": ("laptop", "vpn", "password", "wifi", "printer", "login", "access"),
    "sales": ("quote", "pricing", "buy", "purchase", "license"),
}
_CRITICAL_WORDS = ("down", "outage", "urgent", "asap", "immediately", "critical")
_HIGH_WORDS = ("broken", "error", "cannot", "can't", "fail", "blocked", "lost")
_LOW_WORDS = ("feature request", "suggestion", "would be nice", "someday")
_NEGATIVE_WORDS = (
    "angry",
    "frustrated",
    "unacceptable",
    "terrible",
    "disappointed",
    "ridiculous",
    "still not",
)
_POSITIVE_WORDS = ("thanks", "thank you", "great", "appreciate", "love")
_TAG_WORDS = {
    "billing": ("invoice", "refund", "charge", "payment"),
    "login": ("password", "login", "sign in", "2fa"),
    "hardware": ("laptop", "printer", "monitor", "keyboard"),
    "network": ("vpn", "wifi", "network", "internet"),
    "email": ("email", "outlook", "mailbox"),
    "feature-request": ("feature request", "would be nice", "suggestion"),
    "bug": ("bug", "error", "crash", "broken"),
    "access": ("access", "permission", "shared drive"),
}


def _words(text):
    return re.sub(r"\s+", " ", (text or "").lower())


class MockBackend(AIBackend):
    """Deterministic, offline stand-in used when no API key is configured."""

    name = "mock"
    model_name = "mock"

    def __init__(self):
        self.calls = []  # (task, user) for tests

    def complete_json(self, task, system, user, schema, context=None, max_tokens=1024):
        self.calls.append((task, user))
        context = context or {}
        handler = getattr(self, f"_json_{task}", None)
        if handler is None:
            raise AIError(f"mock backend has no handler for task {task!r}")
        data = handler(user, schema, context)
        try:
            schemas.validate(data, schema)
        except schemas.SchemaError as exc:
            raise AIError(f"the model returned an unexpected shape: {exc}") from exc
        return data

    def complete_text(self, task, system, user, context=None, max_tokens=2048):
        self.calls.append((task, user))
        context = context or {}
        handler = getattr(self, f"_text_{task}", None)
        if handler is None:
            raise AIError(f"mock backend has no handler for task {task!r}")
        return handler(user, context)

    # -- triage (queue, priority, sentiment, urgency, tags) -------------------

    def _json_triage(self, user, schema, context):
        text = _words(context.get("text", user))
        queues = context.get("queues", [])  # [{"slug":..., "title":...}]
        current = context.get("current_queue")
        allowed = schema["properties"]["queue_slug"].get("enum") or [
            q["slug"] for q in queues
        ]

        queue_slug = self._pick_queue(text, queues, allowed, current)
        if any(w in text for w in _CRITICAL_WORDS):
            priority, urgency = 1, "critical"
        elif any(w in text for w in _HIGH_WORDS):
            priority, urgency = 2, "high"
        elif any(w in text for w in _LOW_WORDS):
            priority, urgency = 4, "low"
        else:
            priority, urgency = 3, "normal"
        if any(w in text for w in _NEGATIVE_WORDS):
            sentiment = "negative"
        elif any(w in text for w in _POSITIVE_WORDS):
            sentiment = "positive"
        else:
            sentiment = "neutral"
        vocabulary = schema["properties"]["tags"]["items"].get("enum")
        tags = [
            tag
            for tag, words in _TAG_WORDS.items()
            if any(w in text for w in words)
            and (vocabulary is None or tag in vocabulary)
        ][:5]
        confidence = 0.9 if queue_slug != current else 0.6
        return {
            "queue_slug": queue_slug,
            "priority": priority,
            "confidence": confidence,
            "reasoning": (
                f"Keyword match suggests queue '{queue_slug}' with "
                f"{urgency} urgency (mock backend)."
            ),
            "sentiment": sentiment,
            "urgency": urgency,
            "tags": tags,
        }

    # -- summary -------------------------------------------------------------

    def _json_summary(self, user, schema, context):
        ticket = context.get("ticket")
        count = context.get("followup_count", 0)
        description = (context.get("description") or user).strip()
        first = re.split(r"(?<=[.!?])\s", description, maxsplit=1)[0][:200]
        who = context.get("last_author") or "nobody"
        summary = (
            f"The customer reports: {first} "
            f"There are {count} follow-up(s); the last one is from {who}. "
            f"Status is {context.get('status', 'open')}. (mock backend)"
        )
        return {
            "summary": summary,
            "open_questions": (
                ["Has the customer confirmed the issue still happens?"]
                if count == 0
                else []
            ),
            "next_action": (
                f"Reply to {ticket} with the next step."
                if ticket
                else "Reply to the customer with the next step."
            ),
        }

    # -- knowledge-base answer -----------------------------------------------

    def _json_kb_answer(self, user, schema, context):
        items = context.get("items") or []
        if not items:
            return {
                "answer": "",
                "kb_item_ids": [],
                "can_resolve": False,
                "confidence": 0.0,
            }
        top = items[0]
        score = float(context.get("top_score", 0))
        first = re.split(r"(?<=[.!?])\s", top["answer"].strip(), maxsplit=1)[0]
        return {
            "answer": f'From "{top["title"]}": {first[:300]} (mock backend)',
            "kb_item_ids": [top["id"]],
            "can_resolve": score >= 0.3,
            "confidence": round(min(1.0, score + 0.2), 2),
        }

    # -- translation ---------------------------------------------------------

    def _json_translate(self, user, schema, context):
        # The mock cannot translate; it echoes the text with a visible note so
        # the round trip (request, cache, render) can be demonstrated.
        language = context.get("language", "en")
        text = context.get("text", "")
        return {
            "text": f"{text}\n\n*(mock translation to {language})*",
            "source_language": "en",
        }

    # -- SLA explanation -----------------------------------------------------

    def _text_sla_explain(self, user, context):
        reasons = context.get("reasons") or []
        score = context.get("score", 0)
        why = ", ".join(reasons) if reasons else "no risk factors"
        return (
            f"This ticket scores {score}/100 because of: {why}. "
            "Assign it and reply to the customer today to lower the risk. "
            "(mock backend)"
        )

    # -- natural-language report ---------------------------------------------

    def _json_report(self, user, schema, context):
        """A small keyword parser standing in for the model."""
        text = _words(context.get("question", user))
        queues = context.get("queues", [])
        today = context.get("today")
        allowed = schema["properties"]["filters"]["properties"]["queue_slugs"][
            "items"
        ].get("enum", [])

        queue_slugs = []
        for queue in queues:
            slug = queue["slug"]
            if slug not in allowed:
                continue
            title = _words(queue.get("title", ""))
            hints = _QUEUE_HINTS.get(slug.split("-")[0], ())
            needles = [slug.lower(), *hints] + [w for w in title.split() if len(w) > 3]
            if any(n in text for n in needles):
                queue_slugs.append(slug)

        statuses = []
        if re.search(r"\b(closed|resolved)\b", text):
            statuses = ["resolved", "closed"]
        elif re.search(r"\bopen\b", text):
            statuses = ["open", "reopened"]

        priorities = []
        if "critical" in text:
            priorities = [1]
        elif "high priority" in text:
            priorities = [1, 2]

        created_from = created_to = None
        days = None
        if "last week" in text or "past week" in text or "7 days" in text:
            days = 7
        elif "last month" in text or "past month" in text or "30 days" in text:
            days = 30
        elif "this year" in text or "last year" in text:
            days = 365
        elif "today" in text:
            days = 0
        if days is not None and today is not None:
            created_from = (today - datetime.timedelta(days=days)).isoformat()
            created_to = today.isoformat()

        overdue = bool(re.search(r"\b(late|overdue|missed|past due)\b", text))
        assigned = "any"
        if "unassigned" in text or "nobody" in text or "no owner" in text:
            assigned = "unassigned"
        elif "assigned" in text:
            assigned = "assigned"

        group_by = "none"
        for key, words in (
            ("status", ("by status", "per status")),
            ("priority", ("by priority", "per priority")),
            ("assigned_to", ("by agent", "per agent", "by assignee", "by owner")),
            ("week", ("by week", "per week", "weekly")),
            ("month", ("by month", "per month", "monthly")),
            ("queue", ("by queue", "per queue", "each queue")),
        ):
            if any(w in text for w in words):
                group_by = key
                break
        if group_by == "none" and not queue_slugs:
            group_by = "queue"

        metric = "count"
        if re.search(r"how long|resolution time|time to (resolve|close)|average", text):
            metric = "avg_resolution_hours"
        elif overdue and group_by != "none" and "how many" not in text:
            metric = "overdue_count"
            overdue = False

        parts = [
            {
                "count": "Number of tickets",
                "overdue_count": "Number of overdue tickets",
                "avg_resolution_hours": "Average hours to resolve tickets",
            }[metric]
        ]
        if queue_slugs:
            parts.append(f"in queue(s) {', '.join(queue_slugs)}")
        if statuses:
            parts.append(f"with status {', '.join(statuses)}")
        if overdue:
            parts.append("that are overdue")
        if created_from:
            parts.append(f"created between {created_from} and {created_to}")
        if group_by != "none":
            parts.append(f"grouped by {group_by}")
        return {
            "filters": {
                "queue_slugs": queue_slugs,
                "statuses": statuses,
                "priorities": priorities,
                "created_from": created_from,
                "created_to": created_to,
                "overdue": overdue,
                "assigned": assigned,
            },
            "group_by": group_by,
            "metric": metric,
            "explanation": " ".join(parts) + " (mock backend).",
        }

    # -- reply draft ---------------------------------------------------------

    def _text_reply(self, user, context):
        name = context.get("customer_name") or "there"
        title = context.get("title", "your request")
        instructions = (context.get("instructions") or "").strip()
        kb = context.get("kb_titles") or []
        lines = [f"Hi {name},", ""]
        lines.append(f'Thanks for contacting us about "{title}".')
        if kb:
            lines.append(
                "This looks related to our article "
                + " and ".join(f'"{t}"' for t in kb)
                + ", which may already solve it."
            )
        if instructions:
            lines.append(f"({instructions})")
        lines.append(
            "We are looking into it now and will update you as soon as we have "
            "more information."
        )
        lines += ["", "Kind regards,", context.get("signature") or "Support"]
        return "\n".join(lines)

    @staticmethod
    def _pick_queue(text, queues, allowed, current):
        for queue in queues:
            slug = queue["slug"]
            if slug not in allowed:
                continue
            title = _words(queue.get("title", ""))
            hints = _QUEUE_HINTS.get(slug.split("-")[0], ())
            needles = [h for h in hints] + [w for w in title.split() if len(w) > 3]
            if any(n in text for n in needles):
                return slug
        if current in allowed:
            return current
        return allowed[0]


def get_backend(name=None):
    """Return the configured backend instance.

    ``HELPDESK_AI_BACKEND`` is ``"auto"`` (Anthropic when the package and a
    key are present, otherwise mock), ``"anthropic"`` or ``"mock"``.
    """
    name = name or helpdesk_settings.HELPDESK_AI_BACKEND
    if name == "auto":
        has_key = bool(helpdesk_settings.HELPDESK_AI_API_KEY)
        name = "anthropic" if (anthropic is not None and has_key) else "mock"
    if name == "anthropic":
        return AnthropicBackend()
    if name == "mock":
        return MockBackend()
    raise AIError(f"unknown HELPDESK_AI_BACKEND {name!r}")
