from keyword import iskeyword
from typing import Any


def validate_parameter_name(name: str) -> None:
    if not isinstance(name, str) or not name.isidentifier() or iskeyword(name) or name in ("configuration", "context"):
        raise ValueError("Invalid or reserved SDK parameter name")


def closed_properties(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if (
        not isinstance(schema, dict)
        or schema.keys() - {"type", "properties", "required", "additionalProperties"}
        or schema.get("type") != "object"
        or schema.get("additionalProperties") is not False
    ):
        raise ValueError("Expected a closed object schema")
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not all(
        isinstance(key, str) and isinstance(field, dict) for key, field in properties.items()
    ):
        raise ValueError("Expected object properties")
    required = schema.get("required", [])
    if (
        not isinstance(required, list)
        or not all(isinstance(name, str) and name in properties for name in required)
        or len(set(required)) != len(required)
    ):
        raise ValueError("Expected unique declared required properties")
    return properties
