from json import loads
from uuid import uuid4

import pytest
from pydantic import ValidationError

from umbod.core.connectors.sdk.installed.models import McpOrigin
from umbod.core.connectors.sdk.managed.catalog import check_configuration
from umbod.core.connectors.sdk.managed.catalog_models import (
    ConfigurationFieldRejection, ManagedConnectorConfiguration, ManagedConnectorSummary, SavedConfiguration,
)
from umbod.core.connectors.sdk.managed.configuration_schema import normalize_configuration_schema, pinned_configuration_fields
from umbod.core.connectors.sdk.managed.schema import ManagedValues
from umbod.rest.connectors.configuration_contract import sdk_response
from umbod.rest.connectors.sdk.configuration import ConfigurationChanges
from umbod.rest.connectors.sdk.setup_models import SetupApproval


_SCHEMA = (
    '{"type":"object","properties":{"label":{"type":"string"},"count":{"type":"integer","minimum":0},'
    '"enabled":{"type":"boolean","enum":[false,true]},"ratio":{"type":"number","maximum":1.5,"enum":[0,1.5]},'
    '"omitted":{"type":"string"}},"required":["enabled"],"additionalProperties":false}'
)
_FIELDS = pinned_configuration_fields(normalize_configuration_schema(_SCHEMA))


def test_reviewed_configuration_uses_the_same_scalar_contract_as_setup() -> None:
    values = {"count": 0, "enabled": False, "ratio": 1.5, "label": ""}
    revision = str(uuid4())
    changes = ConfigurationChanges.model_validate({
        "configuration": values, "expected_revision": "a" * 64, "expected_active_revision_id": revision,
        "http_targets": {}, "expected_http_versions": {},
    })
    approval = SetupApproval.model_validate({"configuration": values, "http_targets": {}})
    saved = check_configuration(_FIELDS, approval.configuration)
    assert isinstance(saved, SavedConfiguration)
    assert saved.values == changes.settings()
    summary = ManagedConnectorSummary(uuid4(), "Probe", "Probe", "draft", True, McpOrigin.MCP)
    form = sdk_response(ManagedConnectorConfiguration(summary, _FIELDS, saved, revision, "generation", "b" * 64))
    wire = loads(form.model_dump_json(by_alias=True))
    assert wire["values"] == values
    assert wire["values"]["enabled"] is False
    assert type(wire["values"]["count"]) is int
    properties = wire["schema"]["properties"]
    assert properties["enabled"] == {"type": "boolean", "title": "enabled", "writeOnly": False, "enum": [False, True]}
    assert properties["count"] == {"type": "integer", "title": "count", "writeOnly": False, "minimum": 0}
    assert properties["ratio"] == {"type": "number", "title": "ratio", "writeOnly": False, "maximum": 1.5, "enum": [0, 1.5]}
    assert properties["label"]["minLength"] == 0 and properties["label"]["maxLength"] == 1024


@pytest.mark.parametrize("name,value", [
    ("count", -1), ("count", 1.0), ("count", False), ("enabled", 0), ("enabled", "false"),
    ("ratio", 0.25), ("ratio", True), ("ratio", float("inf")), ("ratio", float("nan")),
])
def test_declared_field_rejects_wrong_types_bounds_and_choices(name: str, value: object) -> None:
    result = check_configuration(_FIELDS, {"enabled": False, name: value})
    assert isinstance(result, ConfigurationFieldRejection) and result.field_name == name


@pytest.mark.parametrize("invalid", [None, [], {}, float("inf"), float("nan"), "x" * 1025])
def test_storage_and_approval_reject_invalid_scalars(invalid: object) -> None:
    with pytest.raises(ValidationError):
        ManagedValues.model_validate({"item": invalid})
    with pytest.raises(ValidationError):
        SetupApproval.model_validate({"configuration": {"item": invalid}, "http_targets": {}})
