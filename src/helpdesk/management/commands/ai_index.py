"""Build or refresh embeddings for knowledge-base items and tickets."""

from django.core.management.base import BaseCommand, CommandError

from helpdesk import settings as helpdesk_settings
from helpdesk.models import KBItem, Ticket


class Command(BaseCommand):
    help = "Embed knowledge-base items (and optionally tickets) for AI search."

    def add_arguments(self, parser):
        parser.add_argument(
            "--tickets", action="store_true", help="Also embed every ticket."
        )
        parser.add_argument(
            "--rebuild",
            action="store_true",
            help="Recompute even when the text has not changed.",
        )
        parser.add_argument(
            "--prune",
            action="store_true",
            help="Delete embeddings whose ticket or KB item is gone.",
        )

    def handle(self, *args, **options):
        if not helpdesk_settings.HELPDESK_AI_ENABLED:
            raise CommandError("HELPDESK_AI_ENABLED is False")
        from helpdesk.ai.embeddings import get_embedder
        from helpdesk.ai.models import AIEmbedding
        from helpdesk.ai.similar import index_kbitem, index_ticket, prune

        embedder = get_embedder()
        self.stdout.write(f"Embedder: {embedder.name} ({embedder.dimensions} dims)")

        changed = 0
        items = KBItem.objects.filter(enabled=True)
        for item in items:
            _, was_changed = index_kbitem(item, embedder, force=options["rebuild"])
            changed += was_changed
        self.stdout.write(f"KB items: {items.count()} seen, {changed} embedded.")

        if options["tickets"]:
            changed = 0
            tickets = Ticket.objects.all()
            for ticket in tickets.iterator():
                _, was_changed = index_ticket(
                    ticket, embedder, force=options["rebuild"]
                )
                changed += was_changed
            self.stdout.write(f"Tickets: {tickets.count()} seen, {changed} embedded.")

        if options["prune"]:
            removed = prune(AIEmbedding.KIND_KBITEM, KBItem)
            removed += prune(AIEmbedding.KIND_TICKET, Ticket)
            self.stdout.write(f"Pruned {removed} stale embedding(s).")
