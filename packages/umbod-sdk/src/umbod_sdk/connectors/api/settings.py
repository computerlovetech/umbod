from json import dumps
from math import isfinite
from re import fullmatch, sub
from typing import Any

from umbod_sdk.connectors.api._closed_schema import closed_properties
CONFIGURATION_FIELD_PATTERN = r"[A-Za-z][A-Za-z0-9_-]{0,47}"
MAX_CONFIGURATION_FIELDS = 16
MAX_CONFIGURATION_VALUE_LENGTH = 1024
_MAX_CONFIGURATION_SCHEMA_BYTES = 16 * 1024
_MAX_LABEL_LENGTH = 120
_MAX_ENUM_CHOICES = 16

_RESERVED_FIELD_NAMES = frozenset({
    "acceptcharset", "action", "autocomplete", "checkvalidity", "configuration", "connectorid", "constructor",
    "csrf", "csrftoken", "draftid", "elements", "encoding", "enctype", "form", "length", "meta", "method",
    "name", "novalidate", "prototype", "redirect", "rel", "rellist", "reportvalidity", "requestsubmit", "reset",
    "returnto", "revisionid", "status", "submit", "target", "tostring", "valueof",
})
_CREDENTIAL_MARKERS = (
    "accesskey", "apikey", "authentication", "authorization", "bearer", "credential", "passphrase",
    "password", "passwd", "privatekey", "secret", "signingkey", "token",
)

_BOUNDS = {
    "string": {"minLength", "maxLength"},
    "integer": {"minimum", "maximum"},
    "number": {"minimum", "maximum"},
    "boolean": set(),
}


def validate_settings_schema(schema: dict[str, Any]) -> None:
    properties = closed_properties(schema)
    if len(properties) > MAX_CONFIGURATION_FIELDS:
        raise ValueError("Too many configuration fields")
    for name, field in properties.items():
        _validate_label(name, field.get("title", name))
        kind = field.get("type")
        if not isinstance(kind, str) or kind not in _BOUNDS:
            raise ValueError("Unsupported configuration field type")
        if field.keys() - {"type", "enum", "title"} - _BOUNDS[kind]:
            raise ValueError("Unsupported configuration field keyword")
        _validate_bounds(field)
        if "enum" in field:
            _validate_enum(field)
    if len(dumps(schema, allow_nan=False, separators=(",", ":"))) > _MAX_CONFIGURATION_SCHEMA_BYTES:
        raise ValueError("Configuration schema exceeds size limit")


def _validate_label(name: str, title: str) -> None:
    if not fullmatch(CONFIGURATION_FIELD_PATTERN, name):
        raise ValueError("Invalid configuration field name")
    if not isinstance(title, str) or not title.strip() or len(title) > _MAX_LABEL_LENGTH or not title.isprintable():
        raise ValueError("Invalid configuration field title")
    compact = sub(r"[^a-z0-9]", "", name.casefold())
    label = sub(r"[^a-z0-9]", "", title.casefold())
    if compact in _RESERVED_FIELD_NAMES or any(marker in compact or marker in label for marker in _CREDENTIAL_MARKERS):
        raise ValueError("Reserved or credential configuration field")


def _matches_type(kind: str, value: object) -> bool:
    if kind == "number":
        return type(value) is int or type(value) is float and isfinite(value)
    return type(value) is {"integer": int, "string": str, "boolean": bool}[kind]


def _validate_bounds(field: dict[str, Any]) -> None:
    kind = field["type"]
    if kind == "string":
        minimum = field.get("minLength", 0)
        maximum = field.get("maxLength", MAX_CONFIGURATION_VALUE_LENGTH)
        if type(minimum) is not int or type(maximum) is not int or not 0 <= minimum <= maximum <= MAX_CONFIGURATION_VALUE_LENGTH:
            raise ValueError("Invalid configuration string bounds")
    elif kind in ("integer", "number"):
        if any(not _matches_type(kind, field[key]) for key in _BOUNDS[kind] if key in field):
            raise ValueError("Invalid configuration numeric bound")
        if "minimum" in field and "maximum" in field and field["minimum"] > field["maximum"]:
            raise ValueError("Inconsistent configuration numeric bounds")


def _validate_enum(field: dict[str, Any]) -> None:
    choices = field["enum"]
    if not isinstance(choices, list) or not 1 <= len(choices) <= _MAX_ENUM_CHOICES:
        raise ValueError("Invalid configuration enum size")
    for choice in choices:
        _validate_value(field, choice)
        if isinstance(choice, str) and not choice.isprintable() and choice != "":
            raise ValueError("Invalid configuration enum text")
    if len(set(choices)) != len(choices):
        raise ValueError("Duplicate configuration enum values")


def _validate_value(field: dict[str, Any], value: Any) -> None:
    if not _matches_type(field["type"], value):
        raise ValueError("Invalid configuration value type")
    if isinstance(value, str):
        if not field.get("minLength", 0) <= len(value) <= field.get("maxLength", MAX_CONFIGURATION_VALUE_LENGTH):
            raise ValueError("Invalid configuration string length")
    elif not field.get("minimum", value) <= value <= field.get("maximum", value):
        raise ValueError("Invalid configuration value range")


def validate_settings(schema: dict[str, Any], configuration: dict[str, Any]) -> None:
    validate_settings_schema(schema)
    properties = schema["properties"]
    if not isinstance(configuration, dict) or configuration.keys() - properties.keys():
        raise ValueError("Unknown configuration fields")
    if set(schema.get("required", [])) - configuration.keys():
        raise ValueError("Missing required configuration fields")
    for name, value in configuration.items():
        field = properties[name]
        _validate_value(field, value)
        if "enum" in field and value not in field["enum"]:
            raise ValueError("Invalid configuration enum choice")
