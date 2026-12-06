import pytest

from umbod.core.connectors.portable.managed.catalog import check_configuration, validate_configuration
from umbod.core.connectors.portable.managed.catalog_models import (
    ConfigurationFieldRejection,
    ConfigurationFieldRejectionCode,
    ManagedConfigurationField,
    ManagedConfigurationFieldRejected,
    ManagedConfigurationRejected,
    SavedConfiguration,
    UnknownConfigurationFields,
)


_FIELDS = (
    ManagedConfigurationField("target", "Target", True, 1, 32, ()),
    ManagedConfigurationField("mode", "Mode", False, 1, 32, ("active", "standby")),
)


def test_configuration_check_keeps_valid_values_unchanged() -> None:
    values = {"target": "  exact value  "}

    assert check_configuration(_FIELDS, values) == SavedConfiguration(values)
    assert validate_configuration(_FIELDS, values) == SavedConfiguration(values)


def test_unknown_field_result_does_not_capture_submitted_data() -> None:
    values = {"private-key": "private-value"}

    assert check_configuration(_FIELDS, values) == UnknownConfigurationFields()
    with pytest.raises(ManagedConfigurationRejected) as raised:
        validate_configuration(_FIELDS, values)

    assert type(raised.value) is ManagedConfigurationRejected
    assert raised.value.code == "unknown_field"


@pytest.mark.parametrize(("values", "code", "field_name"), [
    ({}, "required_field", "target"),
    ({"target": 1}, "invalid_type", "target"),
    ({"target": ""}, "invalid_length", "target"),
    ({"target": "demo", "mode": "not-a-choice"}, "invalid_choice", "mode"),
    ({"target": "line\nbreak"}, "invalid_value", "target"),
    ({"target": "\ud800"}, "invalid_value", "target"),
])
def test_configuration_field_results_preserve_strict_validation_errors(
    values: dict[str, object], code: ConfigurationFieldRejectionCode, field_name: str,
) -> None:
    result = check_configuration(_FIELDS, values)

    assert result == ConfigurationFieldRejection(code, field_name)
    with pytest.raises(ManagedConfigurationFieldRejected) as raised:
        validate_configuration(_FIELDS, values)

    assert raised.value.code == code
    assert raised.value.field_name == field_name
    assert raised.value.__context__ is None
