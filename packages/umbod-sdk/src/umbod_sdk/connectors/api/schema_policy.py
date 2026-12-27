from json import dumps
from re import fullmatch
from typing import Any

from umbod_sdk.connectors.api.handler_contract import HOST_PARAMETERS


_ANNOTATIONS = frozenset({
    "title", "description", "default", "examples", "$comment", "readOnly", "writeOnly", "deprecated",
})
_KEYWORDS = _ANNOTATIONS | {
    "type", "properties", "required", "additionalProperties", "items",
    "minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "enum", "const",
}
_MAX_DEPTH = 8
_MAX_NODES = 128
_MAX_ENTRIES = 32
_MAX_SCHEMA_BYTES = 64 * 1024
_REFERENCE_PREFIX = "#/$defs/"


def base_schema_supported(schema: dict[str, Any]) -> bool:
    return _supported(schema, {}, tool_input=False)


def tool_input_schema_supported(schema: dict[str, Any]) -> bool:
    if not isinstance(schema, dict) or schema.get("type", "object") != "object" or not _bounded_document(schema):
        return False
    definitions = schema.get("$defs", {})
    if not isinstance(definitions, dict) or len(definitions) > _MAX_ENTRIES:
        return False
    if not all(
        isinstance(key, str) and fullmatch(r"[A-Za-z0-9_.-]+", key) and isinstance(value, dict)
        for key, value in definitions.items()
    ):
        return False
    if not _supported(schema, definitions, tool_input=True):
        return False
    properties = schema.get("properties", {})
    return not HOST_PARAMETERS.intersection(properties) and all(key in properties for key in schema.get("required", []))


def _bounded_document(schema: dict[str, Any]) -> bool:
    pending: list[tuple[Any, int]] = [(schema, 0)]
    remaining = _MAX_SCHEMA_BYTES
    while pending:
        value, depth = pending.pop()
        if depth > 32:
            return False
        if isinstance(value, dict | list):
            remaining -= len(value)
            if isinstance(value, dict):
                remaining -= sum(len(key) for key in value if isinstance(key, str))
            if remaining < 0:
                return False
            children = value.values() if isinstance(value, dict) else value
            pending.extend((child, depth + 1) for child in children)
        elif isinstance(value, str):
            remaining -= len(value)
            if remaining < 0:
                return False
    try:
        document = dumps(schema, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
        return len(document.encode("utf-8")) <= _MAX_SCHEMA_BYTES
    except (TypeError, ValueError):
        return False


def _supported(schema: dict[str, Any], definitions: dict[str, Any], *, tool_input: bool) -> bool:
    pending = [(schema, 0, False)]
    pending.extend((definition, 1, False) for definition in definitions.values())
    visited = 0
    while pending:
        node, depth, reference_allowed = pending.pop()
        visited += 1
        if depth > _MAX_DEPTH or visited > _MAX_NODES:
            return False
        if isinstance(node, bool):
            continue
        if not isinstance(node, dict):
            return False
        if reference_allowed and "$ref" in node:
            if not _valid_reference(node, definitions):
                return False
            continue
        if reference_allowed and "anyOf" in node:
            if not _nullable_reference(node):
                return False
            pending.extend((branch, depth + 1, True) for branch in node["anyOf"])
            continue
        keywords = _KEYWORDS | {"$defs"} if tool_input and depth == 0 else _KEYWORDS
        if node.keys() - keywords or not _bounded_fields(node):
            return False
        if tool_input and isinstance(types := node.get("type"), list):
            if len(types) != 2 or types.count("null") != 1:
                return False
        pending.extend((child, depth + 1, tool_input) for child in node.get("properties", {}).values())
        if "items" in node:
            pending.append((node["items"], depth + 1, tool_input))
        if "additionalProperties" in node:
            pending.append((node["additionalProperties"], depth + 1, False))
    return True


def _bounded_fields(node: dict[str, Any]) -> bool:
    properties = node.get("properties", {})
    required = node.get("required", [])
    values = node.get("enum", [])
    return (
        isinstance(properties, dict) and len(properties) <= _MAX_ENTRIES
        and isinstance(required, list) and len(required) <= _MAX_ENTRIES
        and all(isinstance(name, str) for name in required)
        and isinstance(values, list) and len(values) <= _MAX_ENTRIES
        and all(_is_scalar(value) for value in values) and _is_scalar(node.get("const"))
    )


def _is_scalar(value: object) -> bool:
    return value is None or isinstance(value, str | bool | int | float)


def _valid_reference(node: dict[str, Any], definitions: dict[str, Any]) -> bool:
    reference = node.get("$ref")
    return (
        not node.keys() - _ANNOTATIONS - {"$ref"} and isinstance(reference, str)
        and reference.startswith(_REFERENCE_PREFIX) and reference[len(_REFERENCE_PREFIX):] in definitions
    )


def _nullable_reference(node: dict[str, Any]) -> bool:
    branches = node["anyOf"]
    if node.keys() - _ANNOTATIONS - {"anyOf"} or not isinstance(branches, list) or len(branches) != 2:
        return False
    null, reference = branches if branches[0] == {"type": "null"} else reversed(branches)
    return null == {"type": "null"} and isinstance(reference, dict) and "$ref" in reference
