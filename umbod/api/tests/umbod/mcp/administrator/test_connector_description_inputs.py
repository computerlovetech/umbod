import pytest
from pydantic import ValidationError

from umbod.core.administrator.connector_configuration import SetCapabilityDescription
from umbod.mcp.administrator.operations.connectors import UpdateConnector


def _sdk_update(description: str) -> dict[str, object]:
    return {
        "operation": "update_connector_configuration",
        "connector": {"connector_kind": "sdk", "connector_id": "sdk:12345678-1234-4234-8234-123456789abc"},
        "desired_state": {
            "operations": [{
                "operation": "set_capability_description",
                "description": description,
                "expected_revision": 0,
            }],
        },
    }


@pytest.mark.parametrize(
    "description, stored",
    [
        pytest.param("  Find records\t", "Find records", id="trimmed"),
        pytest.param("x" * 300, "x" * 300, id="at-limit"),
    ],
)
def test_sdk_update_accepts_description(description: str, stored: str) -> None:
    update = UpdateConnector.model_validate(_sdk_update(description))

    operation, = update.desired_state.operations
    assert isinstance(operation, SetCapabilityDescription)
    assert operation.description == stored
    assert operation.expected_revision == 0


@pytest.mark.parametrize(
    "description, error_type",
    [
        pytest.param("x" * 301, "string_too_long", id="over-limit"),
        pytest.param(" " + "x" * 300, "string_too_long", id="over-limit-before-trimming"),
        pytest.param("   ", "value_error", id="blank"),
        pytest.param("a\tb", "value_error", id="tab"),
        pytest.param("a\nb", "value_error", id="newline"),
        pytest.param("a\x80b", "value_error", id="c1-control"),
    ],
)
def test_sdk_update_rejects_invalid_description(description: str, error_type: str) -> None:
    with pytest.raises(ValidationError) as rejected:
        UpdateConnector.model_validate(_sdk_update(description))

    issue, = rejected.value.errors()
    assert issue["type"] == error_type
    assert issue["loc"] == ("desired_state", "operations", 0, "set_capability_description", "description")
