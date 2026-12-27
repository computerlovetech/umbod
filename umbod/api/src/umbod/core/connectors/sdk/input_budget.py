from typing import Any

from pydantic import JsonValue


_MAX_DEPTH = 32
_MAX_VALUES = 65_536
_MAX_WORK = 262_144
MAX_DOCUMENT_BYTES = 2 * 1024 * 1024


type _Schema = dict[str, Any] | bool


def within_input_budget(schema: dict[str, Any], arguments: dict[str, JsonValue]) -> bool:
    definitions = schema.get("$defs", {})
    pending: list[tuple[_Schema, JsonValue, int]] = [(schema, arguments, 0)]
    values = 1
    work = 0
    characters = 0
    while pending:
        node, value, depth = pending.pop()
        if depth > _MAX_DEPTH:
            return False
        work += 1
        if isinstance(node, dict) and "anyOf" in node:
            work += 3
            first, second = node["anyOf"]
            node = first if "$ref" in first else second
        if isinstance(node, dict) and "$ref" in node:
            work += 2
            node = definitions[node["$ref"].removeprefix("#/$defs/")]
        fields = node if isinstance(node, dict) else {}
        work += len(fields.get("enum", ()))
        if isinstance(value, dict | list):
            values += len(value)
            work += len(value)
            if values > _MAX_VALUES:
                return False
        if isinstance(value, dict):
            properties = fields.get("properties", {})
            work += len(properties) + len(fields.get("required", ()))
            additional = fields.get("additionalProperties", True)
            for key, child in value.items():
                if not isinstance(key, str):
                    return False
                characters += len(key)
                pending.append((properties.get(key, additional), child, depth + 1))
        elif isinstance(value, list):
            items = fields.get("items", True)
            pending.extend((items, child, depth + 1) for child in value)
        elif isinstance(value, str):
            characters += len(value)
        if work > _MAX_WORK or characters > MAX_DOCUMENT_BYTES:
            return False
    return True
