import pytest

from umbod.core.connectors.sdk.managed.catalog_models import ConfigurationFieldRejection, ConfigurationFieldRejectionCode
from umbod.rest.connectors.sdk.configuration import rejection


@pytest.mark.parametrize(("code", "field"), [
    ("required_field", "workspace"),
    ("invalid_length", "workspace"),
    ("invalid_choice", "mode"),
    ("invalid_type", "mode"),
    ("invalid_value", "workspace"),
])
def test_configuration_rejection_exposes_only_field_and_code(code: ConfigurationFieldRejectionCode, field: str) -> None:
    error = rejection(ConfigurationFieldRejection(code, field))

    assert error.status_code == 422
    assert error.detail == {"code": code, "field": field}
