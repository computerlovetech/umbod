import pytest
from pydantic import ValidationError

from umbod_sdk.connectors import ConfigurationCheckResult
from umbod_sdk.connectors.models import CheckMessage, ConnectorConfigurationCheckResult


@pytest.mark.parametrize("value", [True, False])
def test_constructor_retains_boolean_valid_field(value: bool) -> None:
    result = ConfigurationCheckResult(valid=value)

    assert result.valid is value


def test_valid_factory_returns_valid_result() -> None:
    result = ConfigurationCheckResult.valid()

    assert isinstance(result, ConfigurationCheckResult)
    assert result.valid is True
    assert vars(result) == {"valid": True, "message": None, "field_messages": {}}


@pytest.mark.parametrize(
    "arguments,details",
    [
        (("Invalid credentials",), {}),
        ((), {"message": "Invalid credentials"}),
        ((), {"field_messages": {"token": "Invalid token"}}),
        (("Invalid credentials",), {"field_messages": {"token": "Invalid token"}}),
    ],
)
def test_invalid_factory_preserves_message_and_field_messages(
    arguments: tuple[str, ...], details: dict[str, object]
) -> None:
    result = ConfigurationCheckResult.invalid(*arguments, **details)

    assert isinstance(result, ConfigurationCheckResult)
    assert result.valid is False
    assert result.message == (arguments[0] if arguments else details.get("message"))
    assert result.field_messages == details.get("field_messages", {})


@pytest.mark.parametrize("value", [True, False])
def test_host_check_requires_a_boolean_and_serializes_public_fields(value: bool) -> None:
    schema = ConnectorConfigurationCheckResult.model_json_schema()

    assert "valid" in schema["required"]
    assert schema["properties"]["valid"] == {"title": "Valid", "type": "boolean"}
    assert set(ConnectorConfigurationCheckResult.model_fields) == {"valid", "message", "field_messages"}
    with pytest.raises(ValidationError):
        ConnectorConfigurationCheckResult.model_validate({})
    public = ConfigurationCheckResult(valid=value)
    host = ConnectorConfigurationCheckResult.model_validate(vars(public))
    assert host.valid is value
    assert host.message is CheckMessage.ABSENT
    assert host.model_dump() == vars(public)
    assert host.model_dump(mode="json") == vars(public)


def test_host_check_serializes_nonempty_feedback_without_changing_the_wire_schema() -> None:
    result = ConnectorConfigurationCheckResult(valid=False, message="Check the workspace.")
    assert result.model_dump(mode="json") == {
        "valid": False, "message": "Check the workspace.", "field_messages": {},
    }
    schema = ConnectorConfigurationCheckResult.model_json_schema(mode="serialization")
    assert schema["properties"]["message"]["anyOf"] == [{"minLength": 1, "type": "string"}, {"type": "null"}]


@pytest.mark.parametrize("message", ["", False, 0, {}, []])
def test_host_check_rejects_malformed_feedback(message: object) -> None:
    with pytest.raises(ValidationError):
        ConnectorConfigurationCheckResult.model_validate({"valid": False, "message": message})


def test_public_result_rejects_unexpected_feedback() -> None:
    with pytest.raises(TypeError, match="Unexpected"):
        ConfigurationCheckResult.invalid(reason="rejected")
    with pytest.raises(TypeError, match="at most one"):
        ConfigurationCheckResult.invalid("first", "second")
