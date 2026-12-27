from json import dumps
from typing import Any

import pytest
from jsonschema.exceptions import SchemaError

from umbod_sdk.connectors.api.manifest import validate_manifest_schemas


_REF = {"$ref": "#/$defs/Node"}
_NULL = {"type": "null"}


def _manifest(schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "manifest_version": 2, "connector_id": "tasks", "display_name": "Tasks",
        "description": "Project tasks.", "capability_description": "Read tasks.",
        "configuration_schema": {}, "configuration_check_handler_id": "configuration_check",
        "http_targets": {}, "tools": [{
            "operation_name": "read", "handler_id": "tool:read", "description": "Read tasks.", "input_schema": schema,
        }],
    }


def _input(field: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": {"root": field}, "$defs": {"Node": {"type": "string"}}}


@pytest.mark.parametrize("field", [
    {"$ref": "https://example.invalid/Node"}, {"$ref": "other.json#/$defs/Node"}, {"$ref": "#"},
    {"$ref": "#/$defs/Node/type"}, {"$ref": "#/$defs/%4Eode"}, {"$ref": "#/$defs/Missing"},
    {"$dynamicRef": "#/$defs/Node"}, {"$recursiveRef": "#"}, {"$anchor": "Node"}, {"$id": "Node"},
    {"$schema": "https://json-schema.org/draft/2020-12/schema"}, {"$defs": {}},
    {"items": {"pattern": ".*"}}, {"additionalProperties": _REF}, _REF | {"type": "string"},
    {"anyOf": [_NULL, _NULL]}, {"anyOf": [_REF, _REF]}, {"anyOf": [_NULL, _REF, _REF]},
    {"anyOf": [_REF, {"type": "null", "title": "extra"}]}, {"anyOf": [_NULL, _REF], "minimum": 3},
    {"anyOf": [{"type": "string"}, _NULL]}, {"oneOf": [_REF, _NULL]}, {"allOf": [_REF]},
    {"type": ["integer", "string"]}, {"enum": [[]]}, {"const": {}},
])
def test_unsupported_nested_schemas_are_rejected(field: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="input_schema"):
        validate_manifest_schemas(_manifest(_input({"items": field})))


@pytest.mark.parametrize("definitions", [
    {"Node": _REF}, {"Node": {"anyOf": [_NULL, _REF]}}, {"Node": {}, "Alias": _REF},
    {"Node": {}, "Unused": {"items": {"$ref": "https://example.invalid/"}}},
    {"Node": {}, "Unused": {"pattern": "bad"}}, {"Node": {}, "": {}}, {"Node": {}, "x/y": {}},
    {"Node": {}, "Alias": {"$ref": "#/$defs/Other"}, "Other": {"$ref": "#/$defs/Alias"}},
])
def test_all_definitions_must_be_concrete_even_when_unused(definitions: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="input_schema"):
        validate_manifest_schemas(_manifest(_input(_REF) | {"$defs": definitions}))


@pytest.mark.parametrize("schema", [
    {"type": "array"}, {"required": ["hidden"]}, {"required": ["configuration"]},
    {"properties": {"context": {}}}, _input(_REF) | _REF,
])
def test_root_requires_visible_public_arguments(schema: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="input_schema"):
        validate_manifest_schemas(_manifest(schema))


def _nested(depth: int) -> dict[str, Any]:
    field: dict[str, Any] = {}
    for _ in range(depth):
        field = {"items": field}
    return field


def _nodes(count: int) -> dict[str, Any]:
    properties = {
        str(group): {"properties": {str(i): _REF for i in range(32 if group < 3 else count - 102)}}
        for group in range(4)
    }
    return {"type": "object", "properties": properties, "$defs": {"Node": {"type": "integer"}}}


def _sized(size: int) -> dict[str, Any]:
    field = _input({"description": "é"})
    padding = size - len(dumps(field, ensure_ascii=False, separators=(",", ":")).encode())
    field["properties"]["root"]["description"] += "x" * padding
    return field


def _bounds(size: int) -> dict[str, dict[str, Any]]:
    names = {str(index): {} for index in range(size)}
    return {
        "definitions": {"type": "object", "$defs": names},
        "properties": {"type": "object", "properties": names},
        "required": _input({"required": list(names)}),
        "enum": _input({"enum": list(names)}),
    }


@pytest.mark.parametrize(("valid", "invalid"), [
    (_sized(65536), _sized(65537)), (_nodes(128), _nodes(129)), (_input(_nested(7)), _input(_nested(8))),
    ({"examples": [_nested(30)]}, {"examples": [_nested(31)]}),
    *((schema, _bounds(33)[key]) for key, schema in _bounds(32).items()),
], ids=["bytes", "nodes", "depth", "annotation-depth", *_bounds(32)])
def test_schema_boundaries_are_inclusive(valid: dict[str, Any], invalid: dict[str, Any]) -> None:
    assert validate_manifest_schemas(_manifest(valid)) == _manifest(valid)
    with pytest.raises(ValueError, match="input_schema"):
        validate_manifest_schemas(_manifest(invalid))


def test_accepted_vocabulary_still_requires_a_valid_metaschema() -> None:
    with pytest.raises(SchemaError, match="input_schema"):
        validate_manifest_schemas(_manifest(_input({"minLength": -1})))
