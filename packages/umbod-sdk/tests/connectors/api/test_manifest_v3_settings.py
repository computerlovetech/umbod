from typing import Any

import pytest

from umbod_sdk.connectors.api.settings import (
    validate_settings,
    validate_settings_schema,
)


def _settings(**properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "additionalProperties": False}


@pytest.mark.parametrize("name,title", [
    ("access_key", "Account"), ("Api-Key", "Identifier"), ("authorization", "Label"), ("client_secret", "Label"),
    ("key", "Private key"), ("key", "Refresh To-Ken"), ("key", "Bearer"), ("key", "Pass Word"),
    ("key", "Authentication"), ("key", "Credential"), ("key", "Signing key"), ("key", "passphrase"),
    ("key", " "), ("key", "a" * 121), ("key", "line\nbreak"), ("configuration", "Settings"),
    ("reset", "Reset"), ("constructor", "Constructor"), ("0name", "Label"), ("é", "Label"), ("a" * 49, "Label"),
])
def test_settings_reject_reserved_or_credential_fields(name: str, title: str) -> None:
    schema = _settings(**{name: {"type": "string", "title": title}})
    with pytest.raises(ValueError, match="configuration field"):
        validate_settings_schema(schema)


@pytest.mark.parametrize("field", [
    {"type": "string", "default": "a"}, {"type": "string", "minLength": False},
    {"type": "string", "minLength": -1}, {"type": "string", "maxLength": 1025},
    {"type": "string", "minLength": 2, "maxLength": 1}, {"type": "string", "enum": ["a", "a"]},
    {"type": "string", "enum": ["a\nb"]}, {"type": "string", "enum": ["a"], "maxLength": 0},
    {"type": "string", "enum": [str(i) for i in range(17)]}, {"type": "string", "enum": []},
    {"type": "object"}, {"type": "null"}, {"type": ["boolean"]}, {"type": "boolean", "minimum": 0},
    {"type": "integer", "minimum": False}, {"type": "integer", "maximum": 1.5},
    {"type": "number", "maximum": float("inf")}, {"type": "number", "minimum": 1, "maximum": 0},
    {"type": "number", "enum": [1.0, 1]}, {"type": "boolean", "enum": [1]},
    {"type": "integer", "enum": [1.0]}, {"type": "number", "enum": [float("nan")]},
    {"type": "number", "maximum": 2, "enum": [2.01]}, {"type": "boolean", "enum": [{}]},
])
def test_invalid_field_contract_is_rejected(field: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="configuration"):
        validate_settings_schema(_settings(region=field))


@pytest.mark.parametrize("schema", [
    {}, _settings() | {"additionalProperties": 0}, _settings() | {"required": ["region"]},
    _settings(region={"type": "string"}) | {"required": ["region", "region"]},
    _settings() | {"default": {}}, _settings(**{f"k{i}": {"type": "string"} for i in range(17)}),
    _settings(region={"type": "string", "enum": [str(i) + "a" * 1022 for i in range(16)]}),
])
def test_configuration_schema_is_closed_and_bounded(schema: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="."):
        validate_settings_schema(schema)


def test_validation_does_not_mutate_schema() -> None:
    original = _settings(region={"type": "string"}, count={"type": "integer"})
    validate_settings_schema(original)
    assert original == _settings(region={"type": "string"}, count={"type": "integer"})


@pytest.fixture
def schema() -> dict[str, Any]:
    return _settings(
        region={"type": "string", "title": "Location", "minLength": 1},
        count={"type": "integer", "minimum": 0, "maximum": 2},
        factor={"type": "number", "enum": [-1, 0.5]},
        enabled={"type": "boolean", "enum": [True]},
    ) | {"required": ["region"]}


def test_mixed_scalar_values_accept_limits_without_defaults(schema: dict[str, Any]) -> None:
    validate_settings(schema, {"region": "r" * 1024, "count": 2, "factor": 0.5, "enabled": True})
    validate_settings(schema, {"region": "r", "count": 0, "factor": -1})
    configuration = {"region": "r"}
    validate_settings(schema, configuration)
    assert configuration == {"region": "r"}


@pytest.mark.parametrize("configuration", [
    {}, {"region": "r", "unknown": 1}, {"region": ""}, {"region": "r" * 1025}, {"region": 1},
    {"region": "r", "count": True}, {"region": "r", "count": 1.0}, {"region": "r", "count": -1},
    {"region": "r", "count": 3}, {"region": "r", "count": "1"}, {"region": "r", "enabled": 1},
    {"region": "r", "enabled": False}, {"region": "r", "factor": float("inf")},
    {"region": "r", "factor": float("nan")}, {"region": "r", "factor": 0.4},
])
def test_configuration_values_are_strict_and_bounded(schema: dict[str, Any], configuration: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="configuration"):
        validate_settings(schema, configuration)
