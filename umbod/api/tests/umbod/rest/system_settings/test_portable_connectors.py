import pytest
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.system_settings import save_raw_settings
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_PORTABLE_PATH = "/api/admin/system-settings/portable-connectors"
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
    response = client.get(_PORTABLE_PATH, headers=admin_headers)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["namespace"] == "portable-connectors"
    assert response.json()["settings"] == [{
        "key": "enabled", "schema": {"type": "boolean"}, "value": False,
        "source": "built_in_default", "available_actions": ["set"],
    }]


def _approval_patch(revision: str, operation: dict[str, object]) -> dict[str, object]:
    return {"expected_revision": revision, "operations": [{"key": _APPROVAL_FIELD, **operation}]}


def test_portable_round_trip_preserves_saved_approval(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    initial = client.get(_PORTABLE_PATH, headers=admin_headers).json()
    fallback = client.get(_FILESYSTEM_PATH, headers=admin_headers).json()
    approval = client.patch(
        _FILESYSTEM_PATH, headers=admin_headers,
        json=_approval_patch(fallback["revision"], {"operation": "set", "value": False}),
    ).json()
    assert approval["settings"][0]["value"] is False
    revision = initial["revision"]
    for enabled in (True, False):
        response = client.patch(_PORTABLE_PATH, json=_set(revision, enabled), headers=admin_headers)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["settings"][0]["value"] is enabled
        assert response.json()["settings"][0]["source"] == "admin_override"
        assert client.get(_PORTABLE_PATH, headers=admin_headers).json() == response.json()
        assert client.get(_FILESYSTEM_PATH, headers=admin_headers).json() == approval
        revision = response.json()["revision"]


@pytest.mark.parametrize(
    ("deployment_value", "source"),
    [(None, "built_in_default"), (False, "deployment_default")],
)
def test_portable_only_row_preserves_approval_fallback_after_save_and_reset(
    jwt_settings: APISettings, admin_headers: dict[str, str],
    deployment_value: bool | None, source: str,
) -> None:
    jwt_settings.filesystem.require_mcp_file_deletion_approval = deployment_value
    with TestClient(create_app(jwt_settings, []), headers=admin_headers) as client:
        fallback = client.get(_FILESYSTEM_PATH).json()
        fallback_value = deployment_value is None
        assert fallback["settings"][0]["value"] is fallback_value
        assert fallback["settings"][0]["source"] == source
        initial = client.get(_PORTABLE_PATH).json()
        enabled = client.patch(_PORTABLE_PATH, json=_set(initial["revision"], True))
        assert enabled.status_code == 200
        assert client.get(_FILESYSTEM_PATH).json() == fallback

        operation = {"operation": "set", "value": not fallback_value}
        override = client.patch(
            _FILESYSTEM_PATH, json=_approval_patch(fallback["revision"], operation),
        ).json()
        assert override["settings"][0]["value"] is not fallback_value
        assert override["settings"][0]["source"] == "admin_override"
        assert client.get(_PORTABLE_PATH).json() == enabled.json()

        reset = client.patch(
            _FILESYSTEM_PATH, json=_approval_patch(override["revision"], {"operation": "reset"}),
        )
        assert reset.json() == fallback
        assert client.get(_FILESYSTEM_PATH).json() == fallback
        assert client.get(_PORTABLE_PATH).json() == enabled.json()


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_invalid_persisted_value_returns_sanitized_storage_error(
    jwt_settings: APISettings, admin_headers: dict[str, str], method: str
) -> None:
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(jwt_settings, runtime, [])

    with TestClient(create_app_with_dependency_factories(factories)) as client:
        assert client.portal is not None
        client.portal.call(
            save_raw_settings,
            runtime.database,
            {"portable_connectors_enabled": "false"},
        )
        response = client.request(
            method, _PORTABLE_PATH, json=_set("token", True), headers=admin_headers
        )

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "system_settings_unavailable"}}
