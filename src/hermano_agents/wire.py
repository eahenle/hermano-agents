"""Versioned JSON wire contracts with dependency-free boundary validation."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from enum import Enum
from functools import cache
from importlib.resources import files
from typing import Any

ROOM_EVENT_WIRE_VERSION = "hermano.room-event.v1"
SANDBOX_RESULT_WIRE_VERSION = "hermano.sandbox-result.v1"
REPLAY_EPISODE_WIRE_VERSION = "hermano.replay-episode.v1"
SYNTHETIC_TRANSCRIPT_TURN_WIRE_VERSION = "hermano.synthetic-transcript-turn.v1"
REFERENCE_CONVERSATION_WIRE_VERSION = "hermano.reference-conversation.v1"


class WireContract(str, Enum):
    ROOM_EVENT_V1 = "room-event.v1.schema.json"
    SANDBOX_RESULT_V1 = "sandbox-result.v1.schema.json"
    REPLAY_EPISODE_V1 = "replay-episode.v1.schema.json"
    SYNTHETIC_TRANSCRIPT_TURN_V1 = "synthetic-transcript-turn.v1.schema.json"
    REFERENCE_CONVERSATION_V1 = "reference-conversation.v1.schema.json"


class WireContractViolation(ValueError):
    """A serialized document does not satisfy its versioned wire contract."""


@cache
def load_wire_schema(contract: WireContract) -> dict[str, Any]:
    resource = files("hermano_agents.schemas").joinpath(contract.value)
    return json.loads(resource.read_text(encoding="utf-8"))


def validate_wire_document(
    document: Mapping[str, Any],
    contract: WireContract,
) -> None:
    _validate(document, load_wire_schema(contract), path="$")


def _validate(value: Any, schema: Mapping[str, Any], *, path: str) -> None:
    expected_type = schema.get("type")
    if expected_type is not None and not _matches_type(value, expected_type):
        raise WireContractViolation(f"{path} must have JSON type {_type_label(expected_type)}")
    if "const" in schema and value != schema["const"]:
        raise WireContractViolation(f"{path} must equal {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        raise WireContractViolation(f"{path} must be one of {schema['enum']!r}")
    if isinstance(value, str):
        if len(value) < int(schema.get("minLength", 0)):
            raise WireContractViolation(f"{path} is shorter than minLength")
        if schema.get("format") == "date-time":
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as error:
                raise WireContractViolation(f"{path} is not an ISO date-time") from error
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise WireContractViolation(f"{path} date-time must include an offset")
    if isinstance(value, int) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise WireContractViolation(f"{path} is below minimum")
    if isinstance(value, list):
        if len(value) < int(schema.get("minItems", 0)):
            raise WireContractViolation(f"{path} has fewer items than minItems")
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            raise WireContractViolation(f"{path} has more items than maxItems")
        if schema.get("uniqueItems"):
            encoded_items = [json.dumps(item, sort_keys=True) for item in value]
            if len(encoded_items) != len(set(encoded_items)):
                raise WireContractViolation(f"{path} must contain unique items")
        if "items" in schema:
            for index, item in enumerate(value):
                _validate(item, schema["items"], path=f"{path}[{index}]")
    if isinstance(value, Mapping):
        required = schema.get("required", ())
        missing = [key for key in required if key not in value]
        if missing:
            raise WireContractViolation(f"{path} is missing required fields: {missing}")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            unexpected = sorted(set(value) - set(properties))
            if unexpected:
                raise WireContractViolation(f"{path} has unexpected fields: {unexpected}")
        for key, child_schema in properties.items():
            if key in value:
                _validate(value[key], child_schema, path=f"{path}.{key}")


def _matches_type(value: Any, expected: str | list[str]) -> bool:
    choices = [expected] if isinstance(expected, str) else expected
    return any(_matches_single_type(value, choice) for choice in choices)


def _matches_single_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, Mapping)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    raise WireContractViolation(f"unsupported schema type {expected!r}")


def _type_label(expected: str | list[str]) -> str:
    return expected if isinstance(expected, str) else " or ".join(expected)
