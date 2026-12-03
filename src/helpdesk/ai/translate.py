"""Translate a follow-up into the agent's language. Results are cached per
(follow-up, language) in ``FollowUpTranslation``."""

from django.utils import translation

from helpdesk import settings as helpdesk_settings

from . import prompts, schemas
from .client import get_backend
from .models import FollowUpTranslation


def target_language(requested=None):
    """Language code to translate into: the request, the setting, or the
    agent's current UI language."""
    code = (
        (requested or "").strip()
        or helpdesk_settings.HELPDESK_AI_TRANSLATE_TARGET_LANGUAGE
        or translation.get_language()
        or "en"
    )
    return code.lower()[:10]


def translate_followup(followup, language=None, backend=None, force=False):
    language = target_language(language)
    cached = FollowUpTranslation.objects.filter(
        followup=followup, language=language
    ).first()
    if cached is not None and not force:
        return cached
    backend = backend or get_backend()
    data = backend.complete_json(
        "translate",
        prompts.TRANSLATE_SYSTEM,
        prompts.translate_user(followup.comment or "", language),
        schemas.TRANSLATE_SCHEMA,
        context={"text": followup.comment or "", "language": language},
        max_tokens=2048,
    )
    row, _ = FollowUpTranslation.objects.update_or_create(
        followup=followup,
        language=language,
        defaults={
            "text": data["text"].strip(),
            "source_language": data["source_language"].strip().lower()[:10],
            "model_name": backend.model_name,
        },
    )
    return row
