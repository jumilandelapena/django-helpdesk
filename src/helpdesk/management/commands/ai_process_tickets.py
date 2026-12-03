"""Backfill AI insights (triage, sentiment, tags) and ticket embeddings.

Safe to run from cron; by default it only touches open tickets that have no
insight yet.
"""

from django.core.management.base import BaseCommand, CommandError

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue, Ticket


class Command(BaseCommand):
    help = "Generate AI insights and embeddings for tickets that lack them."

    def add_arguments(self, parser):
        parser.add_argument(
            "-q",
            "--queues",
            nargs="*",
            help="Queue slugs to include (default: all).",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help="Include closed and resolved tickets.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Regenerate even when an insight exists.",
        )
        parser.add_argument("--limit", type=int, default=None)
        parser.add_argument(
            "--backend",
            choices=["auto", "anthropic", "mock"],
            default=None,
            help="Override HELPDESK_AI_BACKEND for this run.",
        )

    def handle(self, *args, **options):
        if not helpdesk_settings.HELPDESK_AI_ENABLED:
            raise CommandError("HELPDESK_AI_ENABLED is False")
        from helpdesk.ai.client import AIError, get_backend
        from helpdesk.ai.triage import process_new_ticket

        backend = get_backend(options["backend"])
        tickets = Ticket.objects.select_related("queue").order_by("-id")
        if options["queues"]:
            slugs = options["queues"]
            missing = set(slugs) - set(
                Queue.objects.filter(slug__in=slugs).values_list("slug", flat=True)
            )
            if missing:
                raise CommandError(f"unknown queue(s): {', '.join(sorted(missing))}")
            tickets = tickets.filter(queue__slug__in=slugs)
        if not options["all"]:
            tickets = tickets.filter(status__in=Ticket.OPEN_STATUSES)
        if not options["force"]:
            tickets = tickets.filter(ai_insight__isnull=True)
        if options["limit"]:
            tickets = tickets[: options["limit"]]

        done = failed = 0
        self.stdout.write(f"Backend: {backend.name} ({backend.model_name})")
        for ticket in tickets:
            try:
                insight = process_new_ticket(ticket, backend=backend)
            except AIError as exc:
                failed += 1
                self.stderr.write(f"#{ticket.pk} failed: {exc}")
                continue
            done += 1
            if insight is not None:
                self.stdout.write(
                    f"#{ticket.pk} {ticket.title[:40]!r}: "
                    f"queue={insight.triage.get('queue_slug')} "
                    f"priority={insight.triage.get('priority')} "
                    f"urgency={insight.urgency} tags={insight.tags}"
                )
        self.stdout.write(f"Processed {done} ticket(s), {failed} failed.")
