import json

import pytest
from pydantic import ValidationError

from umbod.core.groups import RegisterGroup, RegisterGroupMetadata
from umbod.rest.groups.routes import RegisterGroupRequest, UpdateGroupRequest

REGISTRATION = {"group_id": "team"}
UPDATE = {**REGISTRATION, "label": "Team", "description": "", "expected_revision": 1}


def test_id_only_registration_produces_a_plain_command() -> None:
    request = RegisterGroupRequest.model_validate_json(json.dumps(REGISTRATION))
    assert request.command() == RegisterGroup(group_id="team")


def test_registration_with_description_defaults_label_to_group_id() -> None:
    body = {**REGISTRATION, "description": "Operations"}
    request = RegisterGroupRequest.model_validate_json(json.dumps(body))
    assert request.command() == RegisterGroupMetadata(group_id="team", label="team", description="Operations")


@pytest.mark.parametrize(
    "body, field, reason",
    [
        pytest.param({**REGISTRATION, "label": ""}, "label", "value_error", id="empty-label"),
        pytest.param({**REGISTRATION, "label": " "}, "label", "value_error", id="blank-label"),
        pytest.param({**REGISTRATION, "label": "x" * 201}, "label", "string_too_long", id="long-label"),
        pytest.param({**REGISTRATION, "label": None}, "label", "string_type", id="null-label"),
        pytest.param(
            {**REGISTRATION, "description": "x" * 2001}, "description", "string_too_long", id="long-description"
        ),
        pytest.param({**REGISTRATION, "revision": 1}, "revision", "extra_forbidden", id="injected-revision"),
        pytest.param({**REGISTRATION, "permissions": []}, "permissions", "extra_forbidden", id="injected-permissions"),
        pytest.param({"group_id": ""}, "group_id", "value_error", id="empty-id"),
        pytest.param({"group_id": " \n\t"}, "group_id", "value_error", id="blank-id"),
        pytest.param({"group_id": 12}, "group_id", "string_type", id="numeric-id"),
        pytest.param({}, "group_id", "missing", id="missing-id"),
        pytest.param({**REGISTRATION, "issuer": "issuer"}, "issuer", "extra_forbidden", id="injected-issuer"),
    ],
)
def test_registration_rejects_invalid_body(body: dict[str, object], field: str, reason: str) -> None:
    with pytest.raises(ValidationError) as rejected:
        RegisterGroupRequest.model_validate_json(json.dumps(body))
    assert {(error["loc"], error["type"]) for error in rejected.value.errors()} == {((field,), reason)}


def test_update_accepts_metadata_with_positive_integer_revision() -> None:
    request = UpdateGroupRequest.model_validate_json(json.dumps(UPDATE))
    assert request.model_dump() == UPDATE


@pytest.mark.parametrize(
    "field, value, reason",
    [
        pytest.param("label", "", "value_error", id="empty-label"),
        pytest.param("label", "  ", "value_error", id="blank-label"),
        pytest.param("label", "x" * 201, "string_too_long", id="long-label"),
        pytest.param("description", "x" * 2001, "string_too_long", id="long-description"),
        pytest.param("expected_revision", 0, "greater_than", id="zero-revision"),
        pytest.param("expected_revision", True, "int_type", id="boolean-revision"),
        pytest.param("expected_revision", "1", "int_type", id="string-revision"),
        pytest.param("group_id", 12, "string_type", id="numeric-id"),
        pytest.param("issuer", "authority", "extra_forbidden", id="injected-issuer"),
        pytest.param("permissions", [], "extra_forbidden", id="injected-permissions"),
    ],
)
def test_update_rejects_invalid_body(field: str, value: object, reason: str) -> None:
    with pytest.raises(ValidationError) as rejected:
        UpdateGroupRequest.model_validate_json(json.dumps({**UPDATE, field: value}))
    assert {(error["loc"], error["type"]) for error in rejected.value.errors()} == {((field,), reason)}
