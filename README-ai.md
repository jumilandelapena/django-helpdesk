# AI Assistant for django-helpdesk

Ten AI features added to an existing, working open-source ticket system
([django-helpdesk](https://github.com/django-helpdesk/django-helpdesk) 2.6,
Django 6). The point of the project is the *integration*: nothing in the
original workflow changes, every feature is a flag, failures never block a
ticket, and the whole thing runs and is tested without an API key.

Backend: the [Claude API](https://docs.claude.com) through the official
`anthropic` SDK (structured JSON output, prompt caching, server-side
fallbacks). A deterministic **mock backend** answers from keyword tables when
no key is set, so the demo, the test suite and CI work offline.

## Demo video (3 min)

[![Watch the demo on YouTube](https://img.youtube.com/vi/ClJ00a5f-14/maxresdefault.jpg)](https://youtu.be/ClJ00a5f-14)

All ten features in action on the demo data, with the mock backend:
[youtu.be/ClJ00a5f-14](https://youtu.be/ClJ00a5f-14).

## The ten features

| # | Feature | Where it shows up | Model call | Screenshot |
|---|---|---|---|---|
| 1 | **Auto-triage** – suggested queue and priority with a confidence and a reason; *Apply* button or automatic apply above a confidence threshold | Ticket page, "AI Assistant" card | 1 structured call per new ticket | [triage](docs/_static/ai/ticket_panel_triage.png) |
| 2 | **Suggested reply** – a draft answer, optionally steered by a one-line instruction, inserted into the reply box | Ticket page | on click | [reply](docs/_static/ai/ticket_panel_summary_reply.png) |
| 3 | **Knowledge-base answer (RAG)** – answers the customer from your KB articles *while they type*, with links and a "you may not need a ticket" hint | Public and staff new-ticket forms | on pause in typing | [KB answer](docs/_static/ai/public_form_kb_answer.png) |
| 4 | **Thread summary** – one paragraph, open questions and next action; cached until the thread changes | Ticket page | on click, cached | [summary](docs/_static/ai/ticket_panel_summary_reply.png) |
| 5 | **Similar / duplicate tickets** – nearest tickets by local embeddings with a *Merge* link | Ticket page | none | [similar](docs/_static/ai/ticket_panel_similar.png) |
| 6 | **Sentiment and urgency badges** | Ticket page, next to priority | shares call 1 | [badges](docs/_static/ai/ticket_panel_triage.png) |
| 7 | **Auto-tagging** – short tags, optionally restricted to a vocabulary | Ticket page | shares call 1 | [tags](docs/_static/ai/ticket_panel_triage.png) |
| 8 | **Translation** – translate any follow-up into the agent's language; cached per language | Every follow-up | on click, cached | [translate](docs/_static/ai/followup_translate.png) |
| 9 | **SLA risk** – 0–100 score from due date, priority, age, idle time and assignment; *SLA Risk* page and dashboard widget | Sidebar, dashboard | none (optional explanation) | [SLA page](docs/_static/ai/sla_risk_page.png) · [widget](docs/_static/ai/dashboard_sla_widget.png) |
| 10 | **Natural-language reports** – "How many billing tickets were late last week?" becomes a validated filter/group/metric spec, run with the ORM, shown as chart + table + the spec itself | Reports page | 1 structured call | [report](docs/_static/ai/nl_report_page.png) · [by priority](docs/_static/ai/nl_report_by_priority.png) |

![Triage, badges and tags on the ticket page](docs/_static/ai/ticket_panel_triage.png)

![Natural-language report](docs/_static/ai/nl_report_page.png)

## Run the demo in three commands

```bash
uv sync --dev --group test --extra ai        # install (needs uv)
uv run manage.py migrate && uv run manage.py demo_data && uv run manage.py demo_ai
uv run manage.py runserver 8080             # log in as admin / Pa33w0rd
```

Without a key you get the mock backend (every answer says so). To use Claude:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
uv run manage.py demo_ai --force
```

Run the tests (no key needed):

```bash
uv run quicktest.py tests.test_ai_client tests.test_ai_embeddings tests.test_ai_triage \
  tests.test_ai_views tests.test_ai_summary_reply tests.test_ai_kb tests.test_ai_commands \
  tests.test_ai_translate tests.test_ai_sla tests.test_ai_reports
```

## How it is built

Everything lives in one new package, `src/helpdesk/ai/`, plus a handful of
one-line hooks in existing templates. Turning `HELPDESK_AI_ENABLED` off
removes every URL and every UI element.

```
src/helpdesk/ai/
├── client.py      AIBackend interface, AnthropicBackend, MockBackend, get_backend()
├── schemas.py     JSON schemas for every structured answer + a small validator
├── prompts.py     static system prompts (prompt-cached) and user-message builders
├── models.py      TicketAIInsight, AIEmbedding, FollowUpTranslation
├── embeddings.py  hashed bag-of-words vectors (no external service) + cosine search
├── triage.py  summary.py  reply.py  kb.py  similar.py  translate.py  sla.py  reports.py
├── receivers.py   new_ticket_done → triage + index (wrapped; never blocks creation)
├── views.py / urls.py   JSON endpoints and two pages, mounted at ai/
└── management/commands/ai_process_tickets.py, ai_index.py   backfill and cron
```

Design choices worth noticing:

- **One call, four features.** Triage, sentiment, urgency and tags come from a
  single structured request per ticket.
- **Structured output, validated twice.** Each answer is requested as JSON
  with a schema (queue slugs and tag vocabularies become `enum`s), then
  validated again in Python before anything is written.
- **Safe reports.** The model never writes SQL. It fills a small spec that is
  checked against allow-lists and the user's queue permissions, then run with
  ordinary ORM queries. The page shows the exact spec that ran.
- **Local embeddings.** Similar tickets and KB retrieval use a hashed
  bag-of-words vector stored in the database, so there is no second service
  and it works on SQLite.
- **Permissions reused.** Every endpoint goes through the project's existing
  `ticket_perm_check` and `HelpdeskUser` helpers.
- **Fails quietly.** Backend errors become a 503 JSON answer with a message;
  the ticket workflow is never interrupted.
- **Mock first.** The mock backend keys on the task name and returns
  schema-valid answers, so tests assert behaviour, not model output.

## Settings

See [docs/ai.rst](docs/ai.rst). The important ones:

| Setting | Default | Purpose |
|---|---|---|
| `HELPDESK_AI_ENABLED` | `False` | master switch |
| `HELPDESK_AI_BACKEND` | `"auto"` | `anthropic` when a key is present, else `mock` |
| `HELPDESK_AI_MODEL` | `"claude-opus-5-5"` | model id |
| `HELPDESK_AI_TRIAGE_MODE` | `"suggest"` | or `"apply"` with `HELPDESK_AI_TRIAGE_MIN_CONFIDENCE` |
| `HELPDESK_AI_<FEATURE>_ENABLED` | `True` | per-feature switches |
| `HELPDESK_AI_SLA_LLM_EXPLAIN` | `False` | model-written explanation of a risk score |

## Pull requests

The work was done as six stacked pull requests on a fork so each step is
reviewable on its own:

1. [Foundation: backend, mock, settings, models, embeddings, receivers, commands, docs](https://github.com/jumilandelapena/django-helpdesk/pull/1)
2. [Triage, sentiment, urgency and tags](https://github.com/jumilandelapena/django-helpdesk/pull/2)
3. [Thread summary and suggested reply](https://github.com/jumilandelapena/django-helpdesk/pull/3)
4. [Knowledge-base answer (RAG) and similar tickets](https://github.com/jumilandelapena/django-helpdesk/pull/4)
5. [Translation and SLA risk](https://github.com/jumilandelapena/django-helpdesk/pull/5)
6. [Natural-language reports and this showcase](https://github.com/jumilandelapena/django-helpdesk/pull/6)

Tests: 10 test modules, 117 AI tests; full project suite (842) green; `ruff` clean.
