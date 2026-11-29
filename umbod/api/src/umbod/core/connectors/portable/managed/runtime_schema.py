from typing import Any


_MANAGED_SCHEMA_KEYWORDS = frozenset({
    "type", "title", "description", "properties", "required", "additionalProperties", "items",
    "minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "enum", "const",
    "default", "examples", "$comment", "readOnly", "writeOnly", "deprecated",
})
_MAX_SCHEMA_DEPTH = 8
_MAX_SCHEMA_NODES = 128
_MAX_SCHEMA_PROPERTIES = 32
_MAX_ENUM_VALUES = 32


def portable_runtime_schema_supported(schema: dict[str, Any]) -> bool:
    pending: list[tuple[object, int]] = [(schema, 0)]
    visited = 0
    while pending:
        node, depth = pending.pop()
        visited += 1
        if depth > _MAX_SCHEMA_DEPTH or visited > _MAX_SCHEMA_NODES:
            return False
        if isinstance(node, bool):
            continue
        if not isinstance(node, dict) or node.keys() - _MANAGED_SCHEMA_KEYWORDS:
            return False
        properties = node.get("properties", {})
        if not isinstance(properties, dict) or len(properties) > _MAX_SCHEMA_PROPERTIES:
            return False
        required = node.get("required", [])
        if not isinstance(required, list) or len(required) > _MAX_SCHEMA_PROPERTIES:
            return False
        values = node.get("enum", [])
        if not isinstance(values, list) or len(values) > _MAX_ENUM_VALUES or not all(_is_scalar(value) for value in values):
            return False
        if "const" in node and not _is_scalar(node["const"]):
            return False
        pending.extend((child, depth + 1) for child in properties.values())
        pending.extend((node[key], depth + 1) for key in ("items", "additionalProperties") if key in node)
    return True


def _is_scalar(value: object) -> bool:
    return value is None or isinstance(value, str | bool | int | float)
