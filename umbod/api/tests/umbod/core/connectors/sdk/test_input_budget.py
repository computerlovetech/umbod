from typing import Any

import pytest
from pydantic import JsonValue

from umbod.core.connectors.sdk.ports import SdkExecutionError
from umbod.core.connectors.sdk.validation import validated_arguments


_FAILURE = "Invalid arguments"


def _nested(depth: int) -> dict[str, JsonValue]:
    value: JsonValue = True
    for _ in range(depth - 1):
        value = [value]
    return {"value": value}


@pytest.mark.parametrize(("accepted", "rejected"), [
    (_nested(32), _nested(33)),
    ({"value": [0] * 65534}, {"value": [0] * 65535}),
    ({"value": "x" * (2097152 - 12)}, {"value": "x" * (2097152 - 11)}),
], ids=["depth", "values", "document"])
def test_unconstrained_children_count_toward_input_limits(
    accepted: dict[str, JsonValue], rejected: dict[str, JsonValue],
) -> None:
    schema = {"type": "object", "properties": {"value": {}}}
    assert validated_arguments(schema, accepted, _FAILURE) == accepted
    with pytest.raises(SdkExecutionError, match=_FAILURE):
        validated_arguments(schema, rejected, _FAILURE)


def test_one_more_required_check_exceeds_the_exact_work_budget() -> None:
    schema = {"type": "object", "properties": {"values": {"type": "array", "items": {"enum": [1, 2, 3]}}}}
    arguments: dict[str, JsonValue] = {"values": [3] * 52428}
    assert validated_arguments(schema, arguments, _FAILURE) == arguments
    with pytest.raises(SdkExecutionError, match=_FAILURE):
        validated_arguments(schema | {"required": ["values"]}, arguments, _FAILURE)


@pytest.mark.parametrize(("item", "limit"), [
    ({"$ref": "#/$defs/Value"}, 52428),
    ({"anyOf": [{"type": "null"}, {"$ref": "#/$defs/Value"}]}, 32767),
])
def test_reference_and_nullable_steps_consume_work(item: dict[str, Any], limit: int) -> None:
    schema = {
        "type": "object", "$defs": {"Value": {"enum": [1]}},
        "properties": {"values": {"type": "array", "items": item}},
    }
    arguments: dict[str, JsonValue] = {"values": [1] * limit}
    assert validated_arguments(schema, arguments, _FAILURE) == arguments
    with pytest.raises(SdkExecutionError, match=_FAILURE):
        validated_arguments(schema, {"values": [1] * (limit + 1)}, _FAILURE)


@pytest.mark.parametrize("key", ["context", "configuration"])
def test_an_open_schema_cannot_accept_injected_parameters(key: str) -> None:
    with pytest.raises(SdkExecutionError, match=_FAILURE):
        validated_arguments({"type": "object"}, {key: {}}, _FAILURE)
