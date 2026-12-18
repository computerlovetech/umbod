from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.system_settings import read_raw_settings, save_raw_settings
from tests.support.configuration import in_memory_app_settings
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure import AppPersistenceRuntime
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.settings import APISettings

from .conftest import jwt_headers

_SETTINGS_PATH = "/api/admin/system-settings/filesystem"
_FIELD = "require_mcp_file_deletion_approval"
_MCP_SETTINGS_PATH = "/api/admin/system-settings/filesystem-mcp"
_SET_FALSE = {"operation": "set", "key": _FIELD, "value": False}
_RESET = {"operation": "reset", "key": _FIELD}


def _patch(revision: str, operation: dict[str, object]) -> dict[str, object]:
    return {"expected_revision": revision, "operations": [operation]}


def test_get_returns_uncached_built_in_default(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    response = client.get(_SETTINGS_PATH, headers=admin_headers)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    snapshot = response.json()
    assert isinstance(snapshot["revision"], str) and snapshot["revision"]
    assert snapshot == {
        "namespace": "filesystem",
        "revision": snapshot["revision"],
        "settings": [{
            "key": _FIELD,
            "schema": {"type": "boolean"},
            "value": True,
            "source": "built_in_default",
            "available_actions": ["set", "reset"],
        }],
    }


def test_explicit_false_is_shared_across_clients(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    revision = client.get(_SETTINGS_PATH, headers=admin_headers).json()["revision"]
    updated = client.patch(_SETTINGS_PATH, json=_patch(revision, _SET_FALSE), headers=admin_headers)
    with closing(TestClient(client.app)) as other:
        fetched = other.get(
            _SETTINGS_PATH, headers=jwt_headers("second-admin", "umbod-admins")
        )

    assert updated.status_code == fetched.status_code == 200
    assert updated.headers["Cache-Control"] == "no-store"
    assert updated.json() == fetched.json()
    assert updated.json()["revision"] != revision
    setting = updated.json()["settings"][0]
    assert setting["value"] is False
    assert setting["source"] == "admin_override"

    stale = client.patch(_SETTINGS_PATH, json=_patch(revision, _RESET), headers=admin_headers)
    assert stale.status_code == 409
    assert stale.headers["Cache-Control"] == "no-store"
    assert stale.json() == {"detail": {"code": "revision_conflict"}}
    assert client.get(_SETTINGS_PATH, headers=admin_headers).json() == updated.json()


def test_simulated_admin_reset_uses_startup_deployment_default(
    availability: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UMBOD_PROFILE", "local")
    monkeypatch.setenv("UMBOD_AUTH", "dev")
    monkeypatch.setenv("UMBOD_REQUIRE_MCP_FILE_DELETION_APPROVAL", "off")
    settings = in_memory_app_settings()
    settings.rest.metrics_enabled = False
    with TestClient(create_app(settings, [])) as client:
        inherited = client.get(_SETTINGS_PATH).json()
        setting = inherited["settings"][0]
        assert setting["value"] is False
        assert setting["source"] == "deployment_default"

        updated = client.patch(_SETTINGS_PATH, json=_patch(inherited["revision"], _SET_FALSE)).json()
        assert updated["settings"] == [{**setting, "source": "admin_override"}]
        assert updated["revision"] != inherited["revision"]

        reset = client.patch(_SETTINGS_PATH, json=_patch(updated["revision"], _RESET))
        repeated = client.patch(_SETTINGS_PATH, json=_patch(reset.json()["revision"], _RESET))

        assert reset.status_code == repeated.status_code == 200
        assert reset.json() == repeated.json() == inherited


@pytest.mark.parametrize(
    "method,body", [("GET", None), ("PATCH", _patch("token", _SET_FALSE)), ("PATCH", _patch("token", _RESET))]
)
def test_corrupt_persisted_settings_return_503_without_repair(
    jwt_settings: APISettings,
    admin_headers: dict[str, str],
    method: str,
    body: dict[str, object] | None,
) -> None:
    jwt_settings.filesystem.require_mcp_file_deletion_approval = False
    corrupt_document = {_FIELD: "not-a-boolean"}
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(jwt_settings, runtime, [])

    with TestClient(create_app_with_dependency_factories(factories)) as client:
        assert client.portal is not None
        client.portal.call(save_raw_settings, runtime.database, corrupt_document)
        response = client.request(
            method, _SETTINGS_PATH, json=body, headers=admin_headers
        )
        stored = client.portal.call(read_raw_settings, runtime.database)

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "system_settings_unavailable"}}
    assert response.headers["Cache-Control"] == "no-store"
    assert stored == [corrupt_document]


class FailingReadiness:
    def __init__(self, failure: Exception) -> None:
        self._failure = failure

    async def ensure_ready(self) -> None:
        raise self._failure


class UnexpectedReadiness:
    async def ensure_ready(self) -> None:
        pytest.fail("Rejected requests must not reach persistence readiness")


@pytest.mark.parametrize("method", ["GET", "PATCH"])
@pytest.mark.parametrize(
    "failure", [OSError("Private storage information"), PersistenceStartupError("Private startup detail")]
)
def test_request_time_readiness_failure_is_sanitized(
    jwt_settings: APISettings,
    admin_headers: dict[str, str],
    method: str,
    failure: Exception,
) -> None:
    runtime = AppPersistenceRuntime(create_inmemory_runtime().database, FailingReadiness(failure))
    factories = ConnectorApiDependencyFactories.from_settings(jwt_settings, runtime, [])
    with closing(TestClient(create_app_with_dependency_factories(factories))) as client:
        response = client.request(
            method, _SETTINGS_PATH, json=_patch("token", _RESET), headers=admin_headers
        )

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "system_settings_unavailable"}}
    assert response.headers["Cache-Control"] == "no-store"


def test_unexpected_readiness_error_is_not_treated_as_storage_unavailability(
    jwt_settings: APISettings, admin_headers: dict[str, str],
) -> None:
    failure = RuntimeError("readiness programming defect")
    runtime = AppPersistenceRuntime(create_inmemory_runtime().database, FailingReadiness(failure))
    factories = ConnectorApiDependencyFactories.from_settings(jwt_settings, runtime, [])
    with closing(TestClient(create_app_with_dependency_factories(factories))) as client:
        with pytest.raises(RuntimeError, match="readiness programming defect"):
            client.get(_SETTINGS_PATH, headers=admin_headers)


@pytest.mark.parametrize(
    "access,status", [("anonymous", 401), ("non-admin", 403), ("disabled", 401)]
)
def test_access_denials_precede_validation_and_availability(
    jwt_settings: APISettings, access: str, status: int
) -> None:
    if access == "disabled":
        jwt_settings.admin_authentication.mode = "disabled"
    headers = {"X-Umbod-Role": "administrator", "Content-Type": "application/json"}
    if access != "anonymous":
        headers.update(jwt_headers("caller", "umbod-users" if access == "non-admin" else "umbod-admins"))
    runtime = AppPersistenceRuntime(create_inmemory_runtime().database, UnexpectedReadiness())
    factories = ConnectorApiDependencyFactories.from_settings(jwt_settings, runtime, [])
    with closing(TestClient(create_app_with_dependency_factories(factories))) as client:
        for path in ("", "/filesystem", "/filesystem-mcp", "/portable-connectors", "/unknown"):
            url = "/api/admin/system-settings" + path
            responses = [client.get(url, headers=headers)]
            if path:
                responses.append(client.patch(url, headers=headers, content="{"))
                responses.append(client.patch(url, headers=headers, json=_patch("token", _RESET)))
            for response in responses:
                assert response.status_code == status
                assert response.headers["Cache-Control"] == "no-store"


def test_discovery_and_rejected_namespaces_skip_readiness(
    jwt_settings: APISettings, admin_headers: dict[str, str],
) -> None:
    runtime = AppPersistenceRuntime(create_inmemory_runtime().database, UnexpectedReadiness())
    factories = ConnectorApiDependencyFactories.from_settings(jwt_settings, runtime, [])
    with closing(TestClient(create_app_with_dependency_factories(factories))) as client:
        discovery = client.get("/api/admin/system-settings", headers=admin_headers)
        assert discovery.status_code == 200
        assert discovery.headers["Cache-Control"] == "no-store"
        assert discovery.json() == {"items": [{"namespace": "filesystem"}, {"namespace": "portable-connectors"}]}
        body = _patch("token", {"operation": "set", "key": "enabled", "value": False})
        for method in ("GET", "PATCH"):
            unavailable = client.request(method, _MCP_SETTINGS_PATH, headers=admin_headers, json=body)
            assert unavailable.status_code == 409
            assert unavailable.headers["Cache-Control"] == "no-store"
            assert unavailable.json() == {"detail": "MCP filesystem settings require a shared persistent store."}
            unknown = client.request(method, "/api/admin/system-settings/private", headers=admin_headers, json=body)
            assert unknown.status_code == 404
            assert unknown.headers["Cache-Control"] == "no-store"
            assert unknown.json() == {"detail": "Unknown settings namespace"}
            assert client.request(method, _SETTINGS_PATH + "/mcp", headers=admin_headers).status_code == 404


def test_cookie_patch_requires_trusted_origin_and_marker(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    headers = {**admin_headers, "Cookie": "gateway=session"}
    initial = client.get(_SETTINGS_PATH, headers=admin_headers).json()
    body = _patch(initial["revision"], _SET_FALSE)
    rejected = client.patch(_SETTINGS_PATH, json=body, headers=headers)
    assert rejected.status_code == 403
    assert rejected.headers["Cache-Control"] == "no-store"
    assert client.get(_SETTINGS_PATH, headers=admin_headers).json() == initial

    accepted = client.patch(
        _SETTINGS_PATH,
        json=body,
        headers={
            **headers,
            "Origin": "https://site.example.com",
            "X-Umbod-Web-Request": "1",
        },
    )
    assert accepted.status_code == 200
