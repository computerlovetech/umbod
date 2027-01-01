import pytest
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.system_settings import save_raw_settings
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_SDK_PATH = "/api/admin/system-settings/sdk-connectors"
_FILESYSTEM_PATH = "/api/admin/system-settings/filesystem"
_APPROVAL_FIELD = "require_mcp_file_deletion_approval"


def _set(revision: str, enabled: bool) -> dict[str, object]:
    return {
        "expected_revision": revision,
        "operations": [{"operation": "set", "key": "enabled", "value": enabled}],
    }


def test_get_returns_uncached_default_off(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    response = client.get(_SDK_PATH, headers=admin_headers)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["namespace"] == "sdk-connectors"
    assert response.json()["settings"] == [{
        "key": "enabled", "schema": {"type": "boolean"}, "value": False,
        "source": "built_in_default", "available_actions": ["set", "reset"],
    }]


def _approval_patch(revision: str, operation: dict[str, object]) -> dict[str, object]:
    return {"expected_revision": revision, "operations": [{"key": _APPROVAL_FIELD, **operation}]}


def test_sdk_round_trip_preserves_saved_approval(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    initial = client.get(_SDK_PATH, headers=admin_headers).json()
    fallback = client.get(_FILESYSTEM_PATH, headers=admin_headers).json()
    approval = client.patch(
        _FILESYSTEM_PATH, headers=admin_headers,
        json=_approval_patch(fallback["revision"], {"operation": "set", "value": False}),
    ).json()
    assert approval["settings"][0]["value"] is False
    revision = initial["revision"]
    for enabled in (True, False):
        response = client.patch(_SDK_PATH, json=_set(revision, enabled), headers=admin_headers)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["settings"][0]["value"] is enabled
        assert response.json()["settings"][0]["source"] == "admin_override"
        assert client.get(_SDK_PATH, headers=admin_headers).json() == response.json()
        assert client.get(_FILESYSTEM_PATH, headers=admin_headers).json() == approval
        revision = response.json()["revision"]


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_invalid_persisted_value_returns_sanitized_storage_error(
    jwt_settings: APISettings, admin_headers: dict[str, str], method: str
) -> None:
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(jwt_settings, runtime)

    with TestClient(create_app_with_dependency_factories(factories)) as client:
        assert client.portal is not None
        client.portal.call(
            save_raw_settings,
            runtime.database,
            {"sdk_connectors_enabled": "false"},
        )
        response = client.request(
            method, _SDK_PATH, json=_set("token", True), headers=admin_headers
        )

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "system_settings_unavailable"}}
