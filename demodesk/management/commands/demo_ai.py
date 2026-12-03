"""Prepare the demo data for the AI assistant: build the local search index
and run triage on every ticket. Safe to run repeatedly."""

from django.core.management import call_command
from django.core.management.base import BaseCommand

from helpdesk import settings as helpdesk_settings


class Command(BaseCommand):
    help = "Index tickets and KB items and run AI triage over the demo tickets."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Re-run triage on tickets that already have an insight.",
        )

    def handle(self, *args, **options):
        if not helpdesk_settings.HELPDESK_AI_ENABLED:
            self.stderr.write("HELPDESK_AI_ENABLED is off; nothing to do.")
            return
        self.stdout.write("Indexing tickets and knowledge-base items...")
        call_command("ai_index", "--tickets", stdout=self.stdout)
        self.stdout.write("Running triage, sentiment and tags over all tickets...")
        extra = ["--force"] if options["force"] else []
        call_command("ai_process_tickets", "--all", *extra, stdout=self.stdout)
        self.stdout.write(self.style.SUCCESS("Done. Open the dashboard to see it."))
