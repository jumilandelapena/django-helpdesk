from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from helpdesk import settings as helpdesk_settings
from helpdesk.ai import client as ai_client
from helpdesk.ai import schemas
from helpdesk.ai.client import AIError, AnthropicBackend, MockBackend, get_backend

QUEUES = [
    {"slug": "billing", "title": "Billing"},
    {"slug": "it", "title": "IT Support"},
    {"slug": "general", "title": "General"},
]


class GetBackendTests(SimpleTestCase):
    def test_auto_without_key_is_mock(self):
        with (
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_BACKEND", "auto"),
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_API_KEY", None),
        ):
            self.assertIsInstance(get_backend(), MockBackend)

    def test_auto_with_key_is_anthropic(self):
        fake = mock.MagicMock()
        with (
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_BACKEND", "auto"),
            mock.patch.object(helpdesk_settings, "HELPDESK_AI_API_KEY", "sk-test"),
            mock.patch.object(ai_client, "anthropic", fake),
        ):
            backend = get_backend()
        self.assertIsInstance(backend, AnthropicBackend)
        fake.Anthropic.assert_called_once()
        self.assertEqual(fake.Anthropic.call_args.kwargs["api_key"], "sk-test")

    def test_explicit_name_wins(self):
        self.assertIsInstance(get_backend("mock"), MockBackend)

    def test_unknown_backend(self):
        with self.assertRaises(AIError):
            get_backend("bogus")


class MockBackendTests(SimpleTestCase):
    def setUp(self):
        self.backend = MockBackend()
        self.schema = schemas.triage_schema([q["slug"] for q in QUEUES])

    def triage(self, text, current="general"):
        return self.backend.complete_json(
            "triage",
            "sys",
            text,
            self.schema,
            context={"queues": QUEUES, "current_queue": current, "text": text},
        )

    def test_output_validates_against_schema(self):
        data = self.triage("Please refund the invoice you charged twice, urgent!")
        schemas.validate(data, self.schema)  # raises on mismatch
        self.assertEqual(data["queue_slug"], "billing")
        self.assertEqual(data["priority"], 1)
        self.assertEqual(data["urgency"], "critical")
        self.assertIn("billing", data["tags"])

    def test_keeps_current_queue_without_hints(self):
        data = self.triage("Hello, just a quick question about something.")
        self.assertEqual(data["queue_slug"], "general")
        self.assertEqual(data["priority"], 3)
        self.assertEqual(data["sentiment"], "neutral")

    def test_sentiment_words(self):
        negative = self.triage("This is unacceptable, I am very frustrated.")
        positive = self.triage("Thanks, great service!")
        self.assertEqual(negative["sentiment"], "negative")
        self.assertEqual(positive["sentiment"], "positive")

    def test_tag_vocabulary_is_respected(self):
        schema = schemas.triage_schema(["general"], ["billing"])
        data = self.backend.complete_json(
            "triage",
            "sys",
            "my password and my invoice",
            schema,
            context={"queues": QUEUES[2:], "current_queue": "general"},
        )
        self.assertEqual(data["tags"], ["billing"])

    def test_unknown_task(self):
        with self.assertRaises(AIError):
            self.backend.complete_json("nope", "s", "u", {"type": "object"})


class SchemaValidateTests(SimpleTestCase):
    def test_rejects_wrong_type_enum_and_extra_keys(self):
        schema = schemas.triage_schema(["a"])
        good = {
            "queue_slug": "a",
            "priority": 2,
            "confidence": 0.5,
            "reasoning": "x",
            "sentiment": "neutral",
            "urgency": "low",
            "tags": [],
        }
        schemas.validate(good, schema)
        for bad in (
            {**good, "priority": "2"},
            {**good, "queue_slug": "b"},
            {**good, "extra": 1},
            {k: v for k, v in good.items() if k != "tags"},
        ):
            with self.assertRaises(schemas.SchemaError):
                schemas.validate(bad, schema)


def _response(text, stop_reason="end_turn"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="text", text=text)],
    )


class AnthropicBackendTests(SimpleTestCase):
    """The SDK is replaced by a fake module; no network is used."""

    def setUp(self):
        self.fake = mock.MagicMock()

        class _Err(Exception):
            pass

        self.fake.RateLimitError = type("RateLimitError", (_Err,), {})
        self.fake.APIStatusError = type("APIStatusError", (_Err,), {"status_code": 500})
        self.fake.APIConnectionError = type("APIConnectionError", (_Err,), {})
        patcher = mock.patch.object(ai_client, "anthropic", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.create = self.fake.Anthropic.return_value.beta.messages.create
        self.backend = AnthropicBackend(api_key="sk-test", model="claude-test")

    def test_json_call_uses_structured_output_and_validates(self):
        schema = {
            "type": "object",
            "properties": {"a": {"type": "integer"}},
            "required": ["a"],
            "additionalProperties": False,
        }
        self.create.return_value = _response('{"a": 1}')
        data = self.backend.complete_json("t", "sys", "usr", schema)
        self.assertEqual(data, {"a": 1})
        kwargs = self.create.call_args.kwargs
        self.assertEqual(kwargs["model"], "claude-test")
        self.assertEqual(kwargs["output_config"]["format"]["schema"], schema)
        self.assertEqual(kwargs["fallbacks"], "default")
        self.assertEqual(kwargs["messages"][0]["content"], "usr")

    def test_invalid_json_raises(self):
        self.create.return_value = _response("not json")
        with self.assertRaises(AIError):
            self.backend.complete_json("t", "s", "u", {"type": "object"})

    def test_refusal_raises(self):
        self.create.return_value = _response("", stop_reason="refusal")
        with self.assertRaises(AIError):
            self.backend.complete_text("t", "s", "u")

    def test_sdk_errors_become_aierror(self):
        for exc in (
            self.fake.RateLimitError(),
            self.fake.APIStatusError(),
            self.fake.APIConnectionError(),
        ):
            self.create.side_effect = exc
            with self.assertRaises(AIError):
                self.backend.complete_text("t", "s", "u")

    def test_plain_endpoint_when_fallbacks_disabled(self):
        plain = self.fake.Anthropic.return_value.messages.create
        plain.return_value = _response("  hello ")
        with mock.patch.object(helpdesk_settings, "HELPDESK_AI_FALLBACKS", False):
            self.assertEqual(self.backend.complete_text("t", "s", "u"), "hello")
        self.create.assert_not_called()
        self.assertNotIn("fallbacks", plain.call_args.kwargs)
