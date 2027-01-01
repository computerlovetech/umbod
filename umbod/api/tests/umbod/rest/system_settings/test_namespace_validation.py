import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.system_settings import (
    SetSetting, SettingsNamespace, SettingsSource, create_system_settings_service_with_defaults,
)
from umbod.rest.dependencies import DEPENDENCY_FACTORIES_STATE_KEY
from umbod.rest.settings import APISettings
from umbod.rest.system_settings.models import NamespaceResponse, SettingsPatch

_FILESYSTEM = "/api/admin/system-settings/filesystem"
_SDK = "/api/admin/system-settings/sdk-connectors"
_FIELD = "require_mcp_file_deletion_approval"
_RESET = {"operation": "reset", "key": _FIELD}
_SET = {"operation": "set", "key": _FIELD, "value": True}
_BODY = {"expected_revision": "private-revision", "operations": [_RESET]}


@pytest.mark.parametrize(("operation", "location", "reason"), [
    pytest.param(None, (), "model_attributes_type", id="null-operation"),
    pytest.param({}, (), "union_tag_not_found", id="missing-operation"),
    pytest.param({"operation": "set", "key": _FIELD}, ("set", "value"), "missing", id="missing-value"),
    pytest.param({"operation": "private-operation", "key": _FIELD}, (), "union_tag_invalid", id="unknown-operation"),
    pytest.param({**_SET, "private-field": "private-value"}, ("set", "private-field"), "extra_forbidden", id="set-extra"),
    pytest.param({**_RESET, "private-field": "private-value"}, ("reset", "private-field"), "extra_forbidden", id="reset-extra"),
    pytest.param({**_RESET, "value": None}, ("reset", "value"), "extra_forbidden", id="reset-null"),
    pytest.param({**_RESET, "value": False}, ("reset", "value"), "extra_forbidden", id="reset-false"),
    pytest.param({**_SET, "value": "false"}, ("set", "value"), "bool_type", id="set-string"),
    pytest.param({**_SET, "value": 0}, ("set", "value"), "bool_type", id="set-integer"),
    pytest.param({**_SET, "value": None}, ("set", "value"), "bool_type", id="set-null"),
    pytest.param({**_SET, "value": float("nan")}, ("set", "value"), "bool_type", id="set-nan"),
])
def test_patch_rejects_invalid_operation(
    operation: object, location: tuple[str, ...], reason: str,
) -> None:
    with pytest.raises(ValidationError) as rejected:
        SettingsPatch.model_validate({**_BODY, "operations": [operation]})

    issue, = rejected.value.errors()
    assert issue["loc"] == ("operations", 0, *location)
    assert issue["type"] == reason


@pytest.fixture
def saved_override(validation_client: TestClient, jwt_settings: APISettings) -> NamespaceResponse:
    runtime = validation_client.app_state[DEPENDENCY_FACTORIES_STATE_KEY].persistence_runtime
    service = create_system_settings_service_with_defaults(
        runtime.database, defaults=ConfiguredSystemSettingsDefaults(jwt_settings),
    )
    call = validation_client.portal.call
    namespace = SettingsNamespace.FILESYSTEM
    initial = call(service.get_namespace, "administrator", namespace)
    saved = call(
        service.patch_namespace, "administrator", namespace, initial.revision, (SetSetting(key=_FIELD, value=False),),
    )
    assert saved.revision != initial.revision
    assert saved.settings[0].source is SettingsSource.ADMIN_OVERRIDE
    assert saved.settings[0].value is False
    return NamespaceResponse.from_snapshot(saved)


def test_malformed_or_legacy_patch_is_redacted(
    validation_client: TestClient, admin_headers: dict[str, str], subtests: pytest.Subtests,
    saved_override: NamespaceResponse,
) -> None:
    expected = saved_override.model_dump(mode="json", by_alias=True)
    cases = [
        ("empty", ""), ("truncated", "{"), ("invalid-utf8", b'{"private":"\xff"}'),
        ("null", "null"), ("empty-object", "{}"), ("legacy-enabled", '{"enabled":true}'),
        ("legacy-reset", json.dumps({_FIELD: {"operation": "reset"}})),
        ("missing-revision", json.dumps({"operations": [_RESET]})),
        ("empty-revision", json.dumps({**_BODY, "expected_revision": ""})),
        ("numeric-revision", json.dumps({**_BODY, "expected_revision": 5})),
        ("oversized-json-integer", '{"expected_revision":' + "9" * 5000 + "}"),
        ("excessive-json-nesting", "[" * 2000 + "]" * 2000),
        ("missing-operations", json.dumps({"expected_revision": "private-revision"})),
        ("empty-operations", json.dumps({**_BODY, "operations": []})),
        ("extra-field", json.dumps({**_BODY, "private-field": "private-value"})),
        ("duplicate-revision", '{"expected_revision":"private","expected_revision":"private","operations":[{"operation":"reset","key":"require_mcp_file_deletion_approval"}]}'),
    ]
    for case, body in cases:
        with subtests.test(case=case):
            response = validation_client.patch(
                _FILESYSTEM, content=body, headers={**admin_headers, "Content-Type": "application/json"},
            )
            assert response.status_code == 422
            assert response.headers["Cache-Control"] == "no-store"
            assert "private" not in response.text
            assert saved_override.revision not in response.text
            issues = response.json()["detail"]
            assert isinstance(issues, list) and issues
            for issue in issues:
                assert set(issue) == {"loc", "type", "msg"}
                assert issue["msg"] == "Invalid settings request"
            assert validation_client.get(_FILESYSTEM, headers=admin_headers).json() == expected


def test_invalid_operations_are_redacted_and_preserve_override(
    validation_client: TestClient, admin_headers: dict[str, str], subtests: pytest.Subtests,
    saved_override: NamespaceResponse,
) -> None:
    expected = saved_override.model_dump(mode="json", by_alias=True)
    cases = [
        ([{**_SET, "private-field": "private-value"}], ["body", "operations", 0, "set"], "extra_forbidden"),
        ([{"operation": "private-operation", "key": _FIELD}], ["body", "operations", 0], "union_tag_invalid"),
        ([{**_SET, "value": float("nan")}], ["body", "operations", 0, "set", "value"], "bool_type"),
        ([_SET, {**_SET, "key": "private-key"}], ["body", "operations"], "invalid_settings_operation"),
    ]
    for operations, location, reason in cases:
        with subtests.test(reason=reason):
            response = validation_client.patch(
                _FILESYSTEM,
                content=json.dumps({"expected_revision": saved_override.revision, "operations": operations}),
                headers={**admin_headers, "Content-Type": "application/json"},
            )
            assert response.status_code == 422
            assert response.headers["Cache-Control"] == "no-store"
            assert "private" not in response.text
            assert saved_override.revision not in response.text
            assert response.json() == {"detail": [{
                "loc": location, "type": reason, "msg": "Invalid settings request",
            }]}
            assert validation_client.get(_FILESYSTEM, headers=admin_headers).json() == expected


@pytest.mark.parametrize(
    "operation",
    [
        {"operation": "reset", "key": "enabled", "value": False},
        {"operation": "set", "key": "enabled", "value": "true"},
        {"operation": "set", "key": "enabled", "value": 0},
        {"operation": "set", "key": "enabled", "value": None},
        {"operation": "set", "key": "enabled", "value": True, "private": True},
    ],
)
def test_sdk_rejects_malformed_setting_operations(
    validation_client: TestClient, admin_headers: dict[str, str], operation: dict[str, object]
) -> None:
    initial = validation_client.get(_SDK, headers=admin_headers).json()
    response = validation_client.patch(
        _SDK, headers=admin_headers,
        json={"expected_revision": initial["revision"], "operations": [operation]},
    )
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert "private" not in response.text
    assert validation_client.get(_SDK, headers=admin_headers).json() == initial
