AI Assistant
============

django-helpdesk can use `Claude <https://www.anthropic.com/claude>`_ to help
staff and customers:

* **Auto-triage** – suggests (or applies) the right queue and priority for a
  new ticket.
* **Sentiment and urgency** – badges that show how the customer feels and how
  fast they need help.
* **Auto-tagging** – short tags describing product area and issue type.
* **Thread summary** – a paragraph a new agent can read instead of the whole
  ticket.
* **Suggested reply** – a draft answer inserted into the reply box.
* **Knowledge-base answer** – an answer grounded in your KB articles, shown to
  the customer while they type a new ticket.
* **Similar tickets** – likely duplicates, with a link to merge.
* **Translation** – translate a follow-up into the agent's language.
* **SLA risk** – which open tickets are likely to miss their due date.
* **Natural-language reports** – "how many billing tickets were late last
  week?" turned into a safe, validated query and a chart.

Everything is optional and off by default. Features are added to the
existing pages; nothing changes when the assistant is disabled.

Installation
------------

Install the optional dependency::

    pip install django-helpdesk[ai]

Then in ``settings.py``::

    HELPDESK_AI_ENABLED = True

and give the process a key, either through the environment::

    export ANTHROPIC_API_KEY=sk-ant-...

or with ``HELPDESK_AI_API_KEY`` in ``settings.py``.

Finally run the migrations and, if you already have tickets, backfill them::

    python manage.py migrate
    python manage.py ai_index
    python manage.py ai_process_tickets --all

Mock mode
---------

When no key is configured (or ``HELPDESK_AI_BACKEND = "mock"``) a
deterministic offline backend answers from keyword tables. It exists so the
test suite, the demo project and CI work without network access or cost.
The results are crude on purpose; set a key to see the real thing.

Which backend is active is printed by ``ai_process_tickets`` and stored on
every insight (``backend`` and ``model_name``).

How it works
------------

* New tickets from the staff form, the public form, email and the REST API
  all fire ``new_ticket_done``. A receiver runs triage and stores a
  ``TicketAIInsight`` row. Failures are logged and never block ticket
  creation.
* ``ai_process_tickets`` backfills tickets without an insight; run it from
  cron alongside ``get_email``.
* "Similar tickets" and the KB answer use local embeddings (a hashed
  bag-of-words vector, no external service) stored in ``AIEmbedding``.
  ``ai_index`` keeps them current.
* Structured answers (triage, summaries, report specs) are requested as
  JSON with a schema and validated again in Python before use.
* Translations are cached per follow-up and language in
  ``FollowUpTranslation``; the model is called once per pair.
* The SLA risk score (dashboard widget, *SLA Risk* page) is computed
  locally from the due date, priority, age, time since the last follow-up,
  assignment and hold status. It costs nothing and never sends ticket data.
  ``HELPDESK_AI_SLA_LLM_EXPLAIN`` adds an optional model-written explanation.
* Natural-language reports never run model-written SQL. The model returns a
  small filter/group specification which is checked against allow-lists and
  the user's queue permissions, then executed with the ORM.

What is sent to the API
-----------------------

Ticket title and description, follow-up comments (for summaries, replies and
translations), the list of queue names, and the titles and text of the
knowledge-base articles that matched a query. Attachments, email addresses of
other users and custom fields are not sent.

Settings
--------

.. setting:: HELPDESK_AI_ENABLED

   Master switch. Default ``False``.

.. setting:: HELPDESK_AI_BACKEND

   ``"auto"`` (Anthropic when the package and a key are present, otherwise
   mock), ``"anthropic"`` or ``"mock"``. Default ``"auto"``.

.. setting:: HELPDESK_AI_API_KEY

   Claude API key. Defaults to the ``ANTHROPIC_API_KEY`` environment variable.

.. setting:: HELPDESK_AI_MODEL

   Model id. Default ``"claude-opus-5-5"``.

.. setting:: HELPDESK_AI_TIMEOUT

   Seconds to wait for one API call. Default ``20``.

.. setting:: HELPDESK_AI_FALLBACKS

   Let the API re-run a declined request on a fallback model. Default ``True``.

.. setting:: HELPDESK_AI_PROCESS_ON_CREATE

   Analyse tickets as they are created. Default ``True``. Set to ``False``
   and run ``ai_process_tickets`` from cron if you prefer batch processing.

.. setting:: HELPDESK_AI_TRIAGE_ENABLED

   Per-feature switches, all default ``True``: ``HELPDESK_AI_TRIAGE_ENABLED``,
   ``HELPDESK_AI_REPLY_ENABLED``, ``HELPDESK_AI_SUMMARY_ENABLED``,
   ``HELPDESK_AI_KB_ENABLED``, ``HELPDESK_AI_SIMILAR_ENABLED``,
   ``HELPDESK_AI_TRANSLATE_ENABLED``, ``HELPDESK_AI_SLA_ENABLED`` and
   ``HELPDESK_AI_REPORTS_ENABLED``.

.. setting:: HELPDESK_AI_TRIAGE_MODE

   ``"suggest"`` shows the proposal on the ticket page with an *Apply*
   button; ``"apply"`` changes the queue and priority automatically and
   records a private follow-up. Default ``"suggest"``.

.. setting:: HELPDESK_AI_TRIAGE_MIN_CONFIDENCE

   Suggestions below this confidence (0 to 1) are never auto-applied.
   Default ``0.7``.

.. setting:: HELPDESK_AI_TAG_VOCABULARY

   List of allowed tags. Empty (the default) allows free-form tags.

.. setting:: HELPDESK_AI_REPLY_TONE

   Tone for drafted replies. Default ``"friendly and professional"``.

.. setting:: HELPDESK_AI_TRANSLATE_TARGET_LANGUAGE

   Language code used by the *Translate* button. Default ``None`` (the
   agent's current interface language).

.. setting:: HELPDESK_AI_SLA_LLM_EXPLAIN

   Offer a model-written explanation of a ticket's risk score. Default
   ``False`` (the score itself is computed locally and costs nothing).

.. setting:: HELPDESK_AI_EMBEDDING_BACKEND

   With ``HELPDESK_AI_EMBEDDING_DIMENSIONS``.
   ``"hashing"`` (default) with ``512`` dimensions. Change the dimensions and
   run ``ai_index --rebuild --tickets``.

.. setting:: HELPDESK_AI_SIMILARITY_THRESHOLD

   With ``HELPDESK_AI_SIMILARITY_CANDIDATE_LIMIT``.
   Minimum cosine similarity to list a ticket as similar (default ``0.35``)
   and how many recent tickets to compare against (default ``5000``).

Management commands
-------------------

``ai_process_tickets [-q SLUG ...] [--all] [--force] [--limit N] [--backend mock|anthropic]``
   Generate insights and embeddings for tickets that lack them. Open tickets
   only unless ``--all``.

``ai_index [--tickets] [--rebuild] [--prune]``
   Embed knowledge-base items (and tickets), recompute after a settings
   change, and drop embeddings for deleted objects.

``demo_ai [--force]`` (demo project only)
   Runs both of the above over the demo tickets so every feature has
   something to show.

Natural-language reports
------------------------

*Reports* gains an "Ask for a report" box. The question is sent to the model
with the list of queues the user may see and today's date; the model fills a
small form (filters, one grouping, one metric, a sentence of explanation).
That form is validated a second time in Python, against the same allow-lists
and the user's queue permissions, and then run with ordinary ORM queries.
The page shows the explanation, a chart, the table and the exact
specification that was executed. The model never sees ticket contents for
this feature and never writes SQL.
