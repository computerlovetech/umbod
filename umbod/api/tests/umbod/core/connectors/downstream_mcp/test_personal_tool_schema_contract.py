import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from umbod.core.connectors.downstream_mcp.models import DiscoveredToolWithoutOutputSchema, ToolIdentity, ValidatedJsonObject
from umbod.core.connectors.downstream_mcp.personal.tools import ReplacePersonalToolPolicy
from umbod.core.connectors.downstream_mcp.personal.tools.contract_validation import (
    PersonalToolPolicyInvalid,
    validate_arguments,
    validate_contract_schema,
)


def approved(schema: ValidatedJsonObject) -> ReplacePersonalToolPolicy:
    tool = DiscoveredToolWithoutOutputSchema(identity=ToolIdentity(connector_id="personal", downstream_name="lookup"), title="Lookup", description="Approved", input_schema=schema)
    return ReplacePersonalToolPolicy(connector_id="personal", expected_revision="unconfigured", tools=(tool,), native_identities=())


@pytest.mark.parametrize("schema,expected_message", [
    ({"$ref": "#/$defs/missing"}, "Invalid or unresolved contract schema"),
    ({"$ref": "#missing"}, "Invalid or unresolved contract schema"),
    ({"$ref": "#"}, "Schema recurses without descending into data"),
    ({"$defs": {"loop": {"$ref": "#/$defs/loop"}}, "$ref": "#/$defs/loop"}, "Schema recurses without descending into data"),
    ({"allOf": [{"$ref": "#"}]}, "Schema recurses without descending into data"),
    ({"anyOf": [{"type": "null"}, {"$ref": "#"}]}, "Schema recurses without descending into data"),
    (
        {"$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}}, "$ref": "#/$defs/a"},
        "Schema recurses without descending into data",
    ),
    ({"$defs": {"a": {"$anchor": "same"}, "b": {"$anchor": "same"}}}, "Ambiguous local anchor"),
    ({"$ref": "#/default", "default": {"type": "string"}}, "Reference does not target a subschema"),
])
def test_invalid_or_non_descending_references_cannot_be_approved(
    schema: ValidatedJsonObject, expected_message: str,
) -> None:
    with pytest.raises(ValidationError, match=f"Value error, {expected_message}"):
        approved(schema)


@pytest.mark.parametrize("schema", [
    {"type": "object", "properties": {"next": {"$ref": "#"}}},
    {"$defs": {"node": {"type": "object", "properties": {"next": {"$ref": "#/$defs/node"}}}}, "$ref": "#/$defs/node"},
    {"$anchor": "node", "type": "object", "properties": {"next": {"$ref": "#node"}}},
    {"$dynamicAnchor": "node", "type": "object", "properties": {"next": {"$dynamicRef": "#node"}}},
])
def test_recursive_data_schemas_remain_supported_without_network(schema: ValidatedJsonObject) -> None:
    command = approved(schema)
    validate_arguments(command.tools[0], {"next": {"next": {}}})


def test_schema_keywords_are_not_interpreted_inside_properties_or_default_data() -> None:
    schema = {"type": "object", "properties": {"$id": {"type": "string"}, "$ref": {"type": "string"}}, "default": {"$id": "ordinary-data", "$ref": "https://not-a-schema.example"}}
    command = approved(schema)
    validate_arguments(command.tools[0], {"$id": "value", "$ref": "text"})


@pytest.mark.parametrize("schema", [
    {"type": "private-invalid-type"},
    {"$ref": "#/allOf/private-invalid-index", "allOf": [{"type": "string"}]},
    {"$ref": "#/additionalProperties/private-invalid-member", "additionalProperties": False},
])
def test_invalid_draft_schema_or_pointer_is_reported_without_private_details(schema: ValidatedJsonObject) -> None:
    with pytest.raises(PersonalToolPolicyInvalid, match=r"^Invalid or unresolved contract schema$") as failure:
        validate_contract_schema(schema)

    assert failure.value.__context__ is None


@pytest.mark.parametrize("failure_type", [OverflowError, RecursionError])
def test_schema_checker_limit_failures_are_safe_rejections(
    monkeypatch: pytest.MonkeyPatch, failure_type: type[Exception],
) -> None:
    def fail_check(schema: ValidatedJsonObject) -> None:
        raise failure_type("Private schema details")

    monkeypatch.setattr(Draft202012Validator, "check_schema", staticmethod(fail_check))
    with pytest.raises(PersonalToolPolicyInvalid, match=r"^Invalid or unresolved contract schema$") as failure:
        validate_contract_schema({"type": "string"})

    assert failure.value.__context__ is None


def test_unexpected_schema_checker_failure_is_not_an_input_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_check(schema: ValidatedJsonObject) -> None:
        raise RuntimeError("Checker failed unexpectedly")

    monkeypatch.setattr(Draft202012Validator, "check_schema", staticmethod(fail_check))
    with pytest.raises(RuntimeError, match=r"^Checker failed unexpectedly$"):
        validate_contract_schema({"type": "string"})


def test_schema_complexity_is_bounded_before_recursive_validation() -> None:
    schema: ValidatedJsonObject = {"type": "string"}
    for _ in range(60):
        schema = {"type": "object", "properties": {"next": schema}}
    with pytest.raises(ValidationError, match="Value error, Schema exceeds complexity limit"):
        approved(schema)
