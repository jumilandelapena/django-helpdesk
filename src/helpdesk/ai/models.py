"""Models that store AI results. They live in the ``helpdesk`` app so no
extra INSTALLED_APPS entry is needed; ``helpdesk.models`` imports them."""

from typing import ClassVar

from django.db import models
from django.utils.translation import gettext_lazy as _


class TicketAIInsight(models.Model):
    """Everything the AI assistant knows about one ticket."""

    ticket = models.OneToOneField(
        "helpdesk.Ticket", on_delete=models.CASCADE, related_name="ai_insight"
    )
    # {"queue_slug", "priority", "confidence", "reasoning", "applied"}
    triage = models.JSONField(_("Triage"), default=dict, blank=True)
    # {"sentiment", "urgency", "confidence"}
    sentiment = models.JSONField(_("Sentiment"), default=dict, blank=True)
    tags = models.JSONField(_("Tags"), default=list, blank=True)
    summary = models.TextField(_("Summary"), blank=True)
    # {"open_questions": [...], "next_action": "..."}
    summary_details = models.JSONField(default=dict, blank=True)
    # Number of follow-ups when the summary was written, to detect staleness.
    summary_followup_count = models.IntegerField(default=0)
    model_name = models.CharField(max_length=100, blank=True)
    backend = models.CharField(max_length=20, blank=True)
    error = models.TextField(blank=True)
    generated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "helpdesk"
        verbose_name = _("Ticket AI insight")
        verbose_name_plural = _("Ticket AI insights")

    def __str__(self):
        return f"AI insight for {self.ticket_id}"

    @property
    def urgency(self):
        return self.sentiment.get("urgency", "")

    @property
    def sentiment_label(self):
        return self.sentiment.get("sentiment", "")

    @property
    def suggested_queue_slug(self):
        return self.triage.get("queue_slug")

    @property
    def suggested_priority(self):
        return self.triage.get("priority")

    def summary_is_stale(self):
        return self.summary_followup_count != self.ticket.followup_set.count()

    # -- helpers for templates ------------------------------------------------

    def suggested_queue(self):
        slug = self.triage.get("queue_slug")
        if not slug:
            return None
        from helpdesk.models import Queue

        return Queue.objects.filter(slug=slug).first()

    def suggested_priority_display(self):
        from helpdesk.models import Ticket

        return dict(Ticket.PRIORITY_CHOICES).get(self.suggested_priority, "")

    def triage_differs(self):
        """True when the suggestion is not what the ticket has now."""
        triage = self.triage
        if not triage or triage.get("applied"):
            return False
        return (
            triage.get("queue_slug") != self.ticket.queue.slug
            or triage.get("priority") != self.ticket.priority
        )

    def confidence_percent(self):
        return round(100 * float(self.triage.get("confidence", 0)))

    URGENCY_CSS: ClassVar[dict] = {
        "critical": "danger",
        "high": "warning",
        "normal": "secondary",
        "low": "info",
    }
    SENTIMENT_CSS: ClassVar[dict] = {
        "negative": "danger",
        "neutral": "secondary",
        "positive": "success",
    }

    def urgency_css(self):
        return self.URGENCY_CSS.get(self.urgency, "secondary")

    def sentiment_css(self):
        return self.SENTIMENT_CSS.get(self.sentiment_label, "secondary")


class AIEmbedding(models.Model):
    """A vector for a ticket or knowledge-base item, stored as JSON so it
    works on every database backend."""

    KIND_TICKET = "ticket"
    KIND_KBITEM = "kbitem"
    KIND_CHOICES: ClassVar[list] = [(KIND_TICKET, "Ticket"), (KIND_KBITEM, "KB item")]

    kind = models.CharField(max_length=10, choices=KIND_CHOICES, db_index=True)
    object_id = models.PositiveIntegerField()
    vector = models.JSONField()
    dimensions = models.IntegerField()
    embedder = models.CharField(max_length=50)
    text_hash = models.CharField(max_length=40)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "helpdesk"
        unique_together: ClassVar[list] = [("kind", "object_id")]

    def __str__(self):
        return f"{self.kind}:{self.object_id} ({self.embedder})"


class FollowUpTranslation(models.Model):
    followup = models.ForeignKey(
        "helpdesk.FollowUp", on_delete=models.CASCADE, related_name="ai_translations"
    )
    language = models.CharField(max_length=10)
    source_language = models.CharField(max_length=10, blank=True)
    text = models.TextField()
    model_name = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "helpdesk"
        unique_together: ClassVar[list] = [("followup", "language")]

    def __str__(self):
        return f"{self.followup_id} -> {self.language}"
