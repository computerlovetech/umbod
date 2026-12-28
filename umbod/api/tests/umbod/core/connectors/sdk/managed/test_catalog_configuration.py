import pytest

from umbod.core.connectors.sdk.managed.catalog import check_configuration
from umbod.core.connectors.sdk.managed.catalog_models import (
    ConfigurationFieldRejection,
    ConfigurationFieldRejectionCode,
    ManagedConfigurationField,
    SavedConfiguration,
    UnknownConfigurationFields,
)


_FIELDS = (
    ManagedConfigurationField("team", "Team", True, "string", (), 1, 32, None, None),
    ManagedConfigurationField("mode", "Mode", False, "string", ("active", "standby"), 1, 32, None, None),
)


def test_configuration_check_keeps_valid_values_unchanged() -> None:
    values = {"team": "  exact value  "}

    assert check_configuration(_FIELDS, values) == SavedConfiguration(values)


def test_unknown_field_result_does_not_capture_submitted_data() -> None:
    values = {"private-key": "private-value"}

    assert check_configuration(_FIELDS, values) == UnknownConfigurationFields()


@pytest.mark.parametrize(("values", "code", "field_name"), [
    ({}, "required_field", "team"),
    ({"team": 1}, "invalid_type", "team"),
    ({"team": "demo", "mode": 12}, "invalid_type", "mode"),
    ({"team": ""}, "invalid_length", "team"),
    ({"team": "demo", "mode": "not-a-choice"}, "invalid_choice", "mode"),
    ({"team": "line\nbreak"}, "invalid_value", "team"),
    ({"team": "\ud800"}, "invalid_value", "team"),
])
def test_configuration_field_results_preserve_strict_validation_errors(
    values: dict[str, object], code: ConfigurationFieldRejectionCode, field_name: str,
) -> None:
    result = check_configuration(_FIELDS, values)

    assert result == ConfigurationFieldRejection(code, field_name)
