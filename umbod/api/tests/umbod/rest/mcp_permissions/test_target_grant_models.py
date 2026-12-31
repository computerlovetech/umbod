import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from umbod.rest.mcp_permissions.target_grant_models import (
    FilesystemGrantView,
    ReplaceConnectorGrantsRequest,
    ReplaceFilesystemGrantsRequest,
    ReplaceSkillGrantsRequest,
    ReplaceTargetExposureRequest,
)


_ECHO = {"connector_id": "test", "capability_kind": "tool", "capability_key": "echo"}
_CONNECTOR_REQUEST = {"expected_revision": 0, "direct": [_ECHO]}


def test_connector_replacement_round_trips_exact_capabilities() -> None:
    request = ReplaceConnectorGrantsRequest.model_validate_json(json.dumps(_CONNECTOR_REQUEST))
    assert request.model_dump(mode="json") == _CONNECTOR_REQUEST


@pytest.mark.parametrize(
    ("body", "location"),
    [
        ({**_CONNECTOR_REQUEST, "expected_revision": revision}, ("expected_revision",))
        for revision in (True, "0", -1)
    ] + [
        ({"expected_revision": 0}, ("direct",)),
        ({**_CONNECTOR_REQUEST, "direct": [_ECHO, _ECHO]}, ("direct",)),
        ({**_CONNECTOR_REQUEST, "inherited": []}, ("inherited",)),
        ({**_CONNECTOR_REQUEST, "target": {}}, ("target",)),
    ] + [
        ({**_CONNECTOR_REQUEST, "direct": [{**_ECHO, field: value}]}, ("direct", 0, field))
        for field, value in (
            ("connector_id", " "), ("capability_key", ""), ("capability_kind", "unknown"),
            ("granted", True),
        )
    ],
)
def test_connector_replacement_rejects_invalid_fields(
    body: dict[str, object], location: tuple[str | int, ...],
) -> None:
    with pytest.raises(ValidationError) as error:
        ReplaceConnectorGrantsRequest.model_validate_json(json.dumps(body))
    assert [issue["loc"] for issue in error.value.errors()] == [location]


@pytest.mark.parametrize(
    "change",
    [
        {"enabled": 1},
        {"enabled": "true"},
        {"can_edit": True},
        {"expected_etag": "A" * 64},
        {"target": {"kind": "agent", "target_id": "a" * 32}},
        {"direct": [{"source_id": "a" * 32, "name": "review"}]},
        {"direct": [{"source_id": "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA", "name": "review"}]},
        {"direct": [{"source_id": str(uuid4()), "name": "review", "granted": True}]},
        {"direct": [{"source_id": str(uuid4()), "name": "review"}] * 2},
    ],
)
def test_skill_replacement_accepts_only_canonical_direct_assignments(change: dict[str, object]) -> None:
    request = {
        "expected_etag": "a" * 64, "enabled": True,
        "direct": [{"source_id": str(uuid4()), "name": "review"}],
    }
    assert ReplaceSkillGrantsRequest.model_validate(request).model_dump(mode="json") == request
    with pytest.raises(ValidationError):
        ReplaceSkillGrantsRequest.model_validate({**request, **change})


@pytest.mark.parametrize(("gate", "error_type"), [(False, "value_error"), (1, "bool_type")])
def test_disabled_filesystem_view_requires_an_explicit_gate(gate: object, error_type: str) -> None:
    view = {
        "target": {"kind": "service_test", "target_id": "a" * 32},
        "etag": "b" * 64, "can_edit": False, "enabled": False, "node_share_control": True,
        "node_shares_enabled": True, "namespaces": [],
    }
    assert FilesystemGrantView.model_validate({**view, "requires_opt_in": True}).requires_opt_in is True
    with pytest.raises(ValidationError) as error:
        FilesystemGrantView.model_validate({**view, "requires_opt_in": gate})
    assert [issue["type"] for issue in error.value.errors()] == [error_type]


@pytest.mark.parametrize(
    ("fields", "error_type"),
    [
        ({}, "missing"),
        ({"node_share_control": 0}, "bool_type"),
        ({"node_share_control": "false"}, "bool_type"),
        ({"node_share_control": False, "node_shares_enabled": False}, "value_error"),
    ],
)
def test_filesystem_view_requires_consistent_node_share_control(fields: dict[str, object], error_type: str) -> None:
    view = {
        "target": {"kind": "service_test", "target_id": "a" * 32},
        "etag": "b" * 64, "can_edit": True, "enabled": True, "requires_opt_in": False,
        "node_shares_enabled": True, "namespaces": [],
    }
    assert FilesystemGrantView.model_validate({**view, "node_share_control": False}).node_shares_enabled
    with pytest.raises(ValidationError) as error:
        FilesystemGrantView.model_validate({**view, **fields})
    assert [issue["type"] for issue in error.value.errors()] == [error_type]


_ASSIGNMENT = {"namespace_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "access": "read"}


@pytest.mark.parametrize(
    "change",
    [
        {"enabled": 1},
        {"expected_etag": "A" * 64},
        {"node_share_control": True},
        {"node_shares_enabled": 1},
        {"node_shares_enabled": "true"},
        {"issuer": "private"},
        {"requires_opt_in": False},
        {"direct": [{**_ASSIGNMENT, "namespace_id": "a" * 32}]},
        {"direct": [{**_ASSIGNMENT, "namespace_id": _ASSIGNMENT["namespace_id"].upper()}]},
        {"direct": [{**_ASSIGNMENT, "root_node_id": str(uuid4())}]},
        {"direct": [{**_ASSIGNMENT, "access": "none"}]},
        {"direct": [_ASSIGNMENT, {**_ASSIGNMENT, "access": "read_write"}]},
    ],
)
def test_filesystem_replacement_accepts_only_unique_canonical_assignments(change: dict[str, object]) -> None:
    request = {"expected_etag": "a" * 64, "enabled": False, "node_shares_enabled": True, "direct": [_ASSIGNMENT]}
    assert ReplaceFilesystemGrantsRequest.model_validate(request).model_dump(mode="json") == request
    with pytest.raises(ValidationError):
        ReplaceFilesystemGrantsRequest.model_validate({**request, **change})


_CHOICE = {"provider_key": "connector:reports", "mode": "deferred"}


@pytest.mark.parametrize(
    "change",
    [
        {"enabled": 1},
        {"expected_etag": "A" * 64},
        {"providers": []},
        {"overrides": [{**_CHOICE, "source": "groups"}]},
        {"overrides": [{**_CHOICE, "mode": "inherit"}]},
        {"overrides": [{**_CHOICE, "provider_key": "internal:filesystem"}]},
        {"overrides": [{**_CHOICE, "provider_key": "connector:*"}]},
        {"overrides": [{**_CHOICE, "provider_key": "connector:sdk:invalid"}]},
        {"overrides": [_CHOICE, {**_CHOICE, "mode": "direct"}]},
    ],
)
def test_exposure_replacement_accepts_only_unique_connector_choices(change: dict[str, object]) -> None:
    request = {"expected_etag": "a" * 64, "enabled": False, "overrides": [_CHOICE]}
    assert ReplaceTargetExposureRequest.model_validate(request).model_dump(mode="json") == request
    with pytest.raises(ValidationError):
        ReplaceTargetExposureRequest.model_validate({**request, **change})
