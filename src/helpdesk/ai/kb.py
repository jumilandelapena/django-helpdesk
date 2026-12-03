"""Knowledge-base answers (retrieval-augmented generation).

The closest KB items are found with the local embeddings, then the model is
asked to answer *only* from those items. Used on the public submit form
(while the customer types) and on the staff ticket page.
"""

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue

from . import prompts, schemas
from .client import get_backend
from .similar import similar_kbitems

MIN_QUERY_CHARS = 20


def retrieve(text, queue=None, k=3, huser=None):
    """Return ``[(KBItem, score)]`` the user may read, best first."""
    hits = similar_kbitems(text, k=k * 2, queue=queue)
    if huser is not None:
        hits = [(i, s) for i, s in hits if huser.can_access_kbcategory(i.category)]
    return hits[:k]


def suggest(text, queue_slug=None, huser=None, backend=None, k=3):
    """Return a dict ready for JSON: answer, can_resolve, confidence, items.

    ``items`` is a list of ``{id, title, url, score}``. When nothing
    matches, ``answer`` is empty and no model call is made.
    """
    text = (text or "").strip()
    if len(text) < MIN_QUERY_CHARS:
        return {"answer": "", "can_resolve": False, "confidence": 0.0, "items": []}
    queue = Queue.objects.filter(slug=queue_slug).first() if queue_slug else None
    hits = retrieve(text, queue=queue, k=k, huser=huser)
    items = [
        {
            "id": item.pk,
            "title": item.title,
            "url": str(item.get_absolute_url()),
            "score": round(score, 3),
        }
        for item, score in hits
    ]
    if not hits:
        return {"answer": "", "can_resolve": False, "confidence": 0.0, "items": items}

    backend = backend or get_backend()
    kb_items = [item for item, _ in hits]
    data = backend.complete_json(
        "kb_answer",
        prompts.KB_SYSTEM,
        prompts.kb_user(text, kb_items),
        schemas.kb_answer_schema([item.pk for item in kb_items]),
        context={
            "question": text,
            "items": [
                {"id": item.pk, "title": item.title, "answer": item.answer}
                for item in kb_items
            ],
            "top_score": hits[0][1],
        },
        max_tokens=768,
    )
    used = set(data["kb_item_ids"])
    return {
        "answer": data["answer"].strip(),
        "can_resolve": bool(data["can_resolve"]),
        "confidence": max(0.0, min(1.0, float(data["confidence"]))),
        "items": [i for i in items if i["id"] in used] or items[:1],
    }


def kb_enabled():
    return (
        helpdesk_settings.HELPDESK_AI_ENABLED
        and helpdesk_settings.HELPDESK_AI_KB_ENABLED
        and helpdesk_settings.HELPDESK_KB_ENABLED
    )
