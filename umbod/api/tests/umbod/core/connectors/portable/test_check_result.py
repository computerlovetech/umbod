import pytest
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.portable.check_result import checked_configuration_result


@pytest.mark.parametrize("message", [
    "", "  ", "x" * 513, "First line\nSecond line", "Use a value other than private/value",
    "Use a value other than private%2fvalue", 'The input was \\"quoted\\"',
    'The input was café \\"north\\"', 'The input was caf\\u00e9 \\"north\\"',
])
def test_unsafe_feedback_is_omitted_without_changing_the_rejection(message: str) -> None:
    result = checked_configuration_result(
        {"valid": False, "message": message, "field_messages": {"workspace": message}},
        {"workspace", "mode", "region"},
        {"workspace": "private/value", "mode": '"quoted"', "region": 'café "north"'},
    )

    assert result == ConnectorConfigurationCheckResult(valid=False)


def test_valid_check_does_not_expose_author_messages() -> None:
    result = checked_configuration_result(
        {"valid": True, "message": "Success", "field_messages": {"workspace": "No change needed"}},
        {"workspace"},
        {"workspace": "workspace"},
    )

    assert result == ConnectorConfigurationCheckResult(valid=True)
