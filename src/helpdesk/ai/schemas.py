"""JSON schemas for structured Claude responses, plus a small validator.

The validator covers the subset of JSON Schema these schemas use (object,
array, string, integer, number, boolean, enum, required,
additionalProperties). It guards against a backend returning the wrong
shape; it is not a general-purpose implementation.
"""

SENTIMENTS = ["positive", "neutral", "negative"]
URGENCIES = ["low", "normal", "high", "critical"]


def triage_schema(queue_slugs, tag_vocabulary=None):
    tags_items = {"type": "string"}
    if tag_vocabulary:
        tags_items["enum"] = list(tag_vocabulary)
    return {
        "type": "object",
        "properties": {
            "queue_slug": {"type": "string", "enum": list(queue_slugs)},
            "priority": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
            "confidence": {"type": "number"},
            "reasoning": {"type": "string"},
            "sentiment": {"type": "string", "enum": SENTIMENTS},
            "urgency": {"type": "string", "enum": URGENCIES},
            "tags": {"type": "array", "items": tags_items},
        },
        "required": [
            "queue_slug",
            "priority",
            "confidence",
            "reasoning",
            "sentiment",
            "urgency",
            "tags",
        ],
        "additionalProperties": False,
    }


SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "open_questions": {"type": "array", "items": {"type": "string"}},
        "next_action": {"type": "string"},
    },
    "required": ["summary", "open_questions", "next_action"],
    "additionalProperties": False,
}


TRANSLATE_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "source_language": {"type": "string"},
    },
    "required": ["text", "source_language"],
    "additionalProperties": False,
}


def kb_answer_schema(item_ids):
    return {
        "type": "object",
        "properties": {
            "answer": {"type": "string"},
            "kb_item_ids": {
                "type": "array",
                "items": {"type": "integer", "enum": list(item_ids)},
            },
            "can_resolve": {"type": "boolean"},
            "confidence": {"type": "number"},
        },
        "required": ["answer", "kb_item_ids", "can_resolve", "confidence"],
        "additionalProperties": False,
    }


REPORT_STATUSES = ["open", "reopened", "resolved", "closed", "duplicate"]
REPORT_GROUPS = ["queue", "status", "priority", "assigned_to", "week", "month", "none"]
REPORT_METRICS = ["count", "overdue_count", "avg_resolution_hours"]
REPORT_ASSIGNED = ["any", "assigned", "unassigned"]


def report_schema(queue_slugs):
    """Constrained report specification. The model never writes SQL; it fills
    this form and ``reports.ReportSpec`` validates it again before the ORM
    runs it."""
    return {
        "type": "object",
        "properties": {
            "filters": {
                "type": "object",
                "properties": {
                    "queue_slugs": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(queue_slugs)},
                    },
                    "statuses": {
                        "type": "array",
                        "items": {"type": "string", "enum": REPORT_STATUSES},
                    },
                    "priorities": {
                        "type": "array",
                        "items": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
                    },
                    "created_from": {"type": ["string", "null"]},
                    "created_to": {"type": ["string", "null"]},
                    "overdue": {"type": "boolean"},
                    "assigned": {"type": "string", "enum": REPORT_ASSIGNED},
                },
                "required": [
                    "queue_slugs",
                    "statuses",
                    "priorities",
                    "created_from",
                    "created_to",
                    "overdue",
                    "assigned",
                ],
                "additionalProperties": False,
            },
            "group_by": {"type": "string", "enum": REPORT_GROUPS},
            "metric": {"type": "string", "enum": REPORT_METRICS},
            "explanation": {"type": "string"},
        },
        "required": ["filters", "group_by", "metric", "explanation"],
        "additionalProperties": False,
    }


class SchemaError(ValueError):
    pass


_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}


def validate(data, schema, path="$"):
    """Raise ``SchemaError`` if ``data`` does not match ``schema``."""
    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        ok = False
        for t in types:
            py = _TYPES[t]
            if isinstance(data, py) and not (t != "boolean" and isinstance(data, bool)):
                ok = True
                break
        if not ok:
            raise SchemaError(f"{path}: expected {expected}, got {type(data).__name__}")
    if "enum" in schema and data not in schema["enum"]:
        raise SchemaError(f"{path}: {data!r} not in {schema['enum']}")
    if isinstance(data, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in data:
                raise SchemaError(f"{path}: missing required key {key!r}")
        if schema.get("additionalProperties") is False:
            extra = set(data) - set(props)
            if extra:
                raise SchemaError(f"{path}: unexpected keys {sorted(extra)}")
        for key, sub in props.items():
            if key in data:
                validate(data[key], sub, f"{path}.{key}")
    elif isinstance(data, list) and "items" in schema:
        for i, item in enumerate(data):
            validate(item, schema["items"], f"{path}[{i}]")
    return data
