"""Embeddings for tickets and knowledge-base items, and similarity search."""

from helpdesk import settings as helpdesk_settings
from helpdesk.models import KBItem, Ticket

from .embeddings import cosine_top_k, get_embedder, text_hash
from .models import AIEmbedding


def ticket_text(ticket):
    return f"{ticket.title}\n{ticket.description or ''}"


def kbitem_text(item):
    return f"{item.title}\n{item.question}\n{item.answer}"


def _store(kind, object_id, text, embedder=None, force=False):
    embedder = embedder or get_embedder()
    digest = text_hash(text)
    row = AIEmbedding.objects.filter(kind=kind, object_id=object_id).first()
    if (
        row is not None
        and not force
        and row.text_hash == digest
        and row.embedder == embedder.name
    ):
        return row, False
    vector = embedder.embed(text)
    if row is None:
        row = AIEmbedding(kind=kind, object_id=object_id)
    row.vector = vector
    row.dimensions = len(vector)
    row.embedder = embedder.name
    row.text_hash = digest
    row.save()
    return row, True


def index_ticket(ticket, embedder=None, force=False):
    return _store(
        AIEmbedding.KIND_TICKET, ticket.pk, ticket_text(ticket), embedder, force
    )


def index_kbitem(item, embedder=None, force=False):
    return _store(AIEmbedding.KIND_KBITEM, item.pk, kbitem_text(item), embedder, force)


def prune(kind, model):
    """Delete embeddings whose object no longer exists. Returns the count."""
    live = set(model.objects.values_list("pk", flat=True))
    stale = AIEmbedding.objects.filter(kind=kind).exclude(object_id__in=live)
    count = stale.count()
    stale.delete()
    return count


def _rows(kind, embedder, exclude_ids=(), limit=None):
    qs = (
        AIEmbedding.objects.filter(kind=kind, embedder=embedder.name)
        .exclude(object_id__in=list(exclude_ids))
        .order_by("-object_id")
    )
    if limit:
        qs = qs[:limit]
    return [(row.object_id, row.vector) for row in qs]


def similar_tickets(ticket, k=5, threshold=None):
    """Return ``[(Ticket, score)]`` most similar to ``ticket``, best first."""
    embedder = get_embedder()
    row, _ = index_ticket(ticket, embedder)
    threshold = (
        helpdesk_settings.HELPDESK_AI_SIMILARITY_THRESHOLD
        if threshold is None
        else threshold
    )
    rows = _rows(
        AIEmbedding.KIND_TICKET,
        embedder,
        exclude_ids=[ticket.pk],
        limit=helpdesk_settings.HELPDESK_AI_SIMILARITY_CANDIDATE_LIMIT,
    )
    # Ask for extra so merged tickets can be dropped without losing results.
    hits = cosine_top_k(row.vector, rows, k=k * 3, threshold=threshold)
    by_id = {
        t.pk: t
        for t in Ticket.objects.filter(
            pk__in=[pk for pk, _ in hits], merged_to__isnull=True
        ).select_related("queue")
    }
    return [(by_id[pk], score) for pk, score in hits if pk in by_id][:k]


def similar_kbitems(text, k=3, queue=None):
    """Return ``[(KBItem, score)]`` for free text, best first."""
    embedder = get_embedder()
    items = KBItem.objects.filter(enabled=True).select_related("category")
    if queue is not None:
        items = items.filter(category__queue=queue) | items.filter(
            category__queue__isnull=True
        )
    items = {item.pk: item for item in items}
    for item in items.values():
        index_kbitem(item, embedder)
    rows = [
        (row.object_id, row.vector)
        for row in AIEmbedding.objects.filter(
            kind=AIEmbedding.KIND_KBITEM,
            embedder=embedder.name,
            object_id__in=list(items),
        )
    ]
    hits = cosine_top_k(embedder.embed(text), rows, k=k, threshold=0.05)
    return [(items[pk], score) for pk, score in hits]
