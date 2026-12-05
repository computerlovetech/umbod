from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.core.filesystem.models import AccessGrant, Principal, PrincipalType
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_STREAM_EVENT_TYPE = "filesystem.discovery_changed"
_NODE_ID = "894ab745-8260-49c4-9e73-cb35dab8e639"
_FILESYSTEM_REQUESTS = (
    ("GET", "/api/me/filesystem/namespaces"),
    ("POST", "/api/me/filesystem/home"),
    ("GET", f"/api/me/filesystem/nodes/{_NODE_ID}"),
    ("GET", f"/api/me/filesystem/nodes/{_NODE_ID}/children"),
    ("GET", f"/api/me/filesystem/uploads/{_NODE_ID}"),
    ("GET", "/api/admin/filesystem/namespaces"),
    ("POST", "/api/admin/filesystem/namespaces"),
    ("DELETE", f"/api/admin/filesystem/namespaces/{_NODE_ID}"),
    ("GET", "/api/admin/system-settings/filesystem"),
    ("PATCH", "/api/admin/system-settings/filesystem"),
    ("PUT", f"/api/filesystem/uploads/{_NODE_ID}/transfer"),
    ("GET", "/api/filesystem/openapi.json"),
)


def _settings(*, filesystem_enabled: bool) -> APISettings:
    return APISettings(
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        connector_store={"type": "inmemory"},
        rest={"metrics_enabled": False},
        filesystem={"enabled": filesystem_enabled},
    )


@pytest.fixture(autouse=True)
def connector_availability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "availability.json"
    path.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(path))


@pytest.fixture
def enabled_client() -> Iterator[TestClient]:
    with TestClient(create_app(settings=_settings(filesystem_enabled=True), connector_registrations=[])) as client:
        yield client


@pytest.fixture
def disabled_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    def refuse_content_driver(_config: object) -> None:
        raise AssertionError("content storage must not be constructed without the filesystem")

    monkeypatch.setattr("umbod.rest.factories.create_content_driver", refuse_content_driver)
    with TestClient(create_app(settings=_settings(filesystem_enabled=False), connector_registrations=[])) as client:
        yield client


def _schema_paths(client: TestClient) -> list[str]:
    assert isinstance(client.app, FastAPI)
    return [
        f"{route.path}{route.app.openapi_url}"
        for route in client.app.routes
        if isinstance(route, Mount) and isinstance(route.app, FastAPI) and route.app.openapi_url
    ]


def _documented_paths(client: TestClient) -> set[str]:
    paths: set[str] = set()
    for schema_path in _schema_paths(client):
        response = client.get(schema_path)
        assert response.status_code == 200, schema_path
        paths.update(f"{schema_path.removesuffix('/openapi.json')}{path}" for path in response.json()["paths"])
    return paths


@pytest.mark.parametrize(("method", "path"), _FILESYSTEM_REQUESTS)
def test_filesystem_routes_exist_by_default(enabled_client: TestClient, method: str, path: str) -> None:
    assert enabled_client.request(method, path).status_code != 404


@pytest.mark.parametrize(("method", "path"), _FILESYSTEM_REQUESTS)
def test_filesystem_routes_are_absent_when_disabled(disabled_client: TestClient, method: str, path: str) -> None:
    assert disabled_client.request(method, path).status_code == 404


def test_disabled_filesystem_is_absent_from_every_served_schema(
    enabled_client: TestClient, disabled_client: TestClient,
) -> None:
    enabled_paths = _documented_paths(enabled_client)
    disabled_paths = _documented_paths(disabled_client)
    removed = enabled_paths - disabled_paths

    assert removed
    assert all("/filesystem" in path for path in removed)
    assert not any("filesystem" in path for path in disabled_paths)
    assert disabled_paths == {path for path in enabled_paths if "filesystem" not in path}
    assert {"/api/admin/openapi.json", "/api/me/openapi.json"} <= set(_schema_paths(disabled_client))
    assert "/api/filesystem/openapi.json" in _schema_paths(enabled_client)
    for schema_path in _schema_paths(disabled_client):
        assert "filesystem" not in schema_path
        schema = disabled_client.get(schema_path).text.lower()
        assert "filesystem" not in schema.replace(_STREAM_EVENT_TYPE, "")


def test_other_system_settings_sections_remain_when_filesystem_is_disabled(disabled_client: TestClient) -> None:
    portable = disabled_client.get("/api/admin/system-settings/portable-connectors")
    mappings = disabled_client.get("/api/admin/system-settings/provider-group-mappings")

    assert portable.status_code == 200
    assert mappings.status_code == 200


def test_other_apis_remain_when_filesystem_is_disabled(disabled_client: TestClient) -> None:
    assert disabled_client.get("/api/admin/groups").json() == {"groups": []}
    assert disabled_client.get("/api/me/profile").status_code == 200
    assert disabled_client.get("/api/system/health").status_code == 200


def test_group_deletion_works_when_filesystem_is_disabled(disabled_client: TestClient) -> None:
    assert disabled_client.post("/api/admin/groups", json={"group_id": "team"}).status_code == 204

    assert disabled_client.delete("/api/admin/groups/team").status_code == 204
    assert disabled_client.get("/api/admin/groups").json() == {"groups": []}


def test_dormant_filesystem_grant_still_blocks_group_deletion_when_disabled() -> None:
    settings = _settings(filesystem_enabled=False)
    runtime = ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    app: FastAPI = create_app_with_dependency_factories(
        ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
    )
    policies = DatabaseAccessControl(runtime.database)
    grant = AccessGrant(
        node_id=uuid4(),
        principal=Principal(type=PrincipalType.GROUP, issuer="", id="team"),
        permissions=set(),
        recursive=False,
    )
    with TestClient(app) as client:
        assert client.post("/api/admin/groups", json={"group_id": "team"}).status_code == 204
        client.portal.call(policies.add_grant, grant)

        assert client.delete("/api/admin/groups/team").status_code == 409

        client.portal.call(policies.remove_grant, grant.node_id, grant.principal)

        assert client.delete("/api/admin/groups/team").status_code == 204
        assert client.get("/api/admin/groups").json() == {"groups": []}


def test_turning_the_filesystem_off_and_on_again_keeps_its_data(tmp_path: Path) -> None:
    store = {"type": "sqlite", "sqlite_path": str(tmp_path / "umbod.sqlite3")}
    content = {"type": "local", "directory": str(tmp_path / "content")}

    def restarted(*, filesystem_enabled: bool) -> TestClient:
        settings = APISettings(
            admin_authentication={"mode": "simulation", "simulated_admin": True},
            connector_store=store,
            rest={"metrics_enabled": False},
            filesystem={"enabled": filesystem_enabled, "content": content},
        )
        return TestClient(create_app(settings=settings, connector_registrations=[]))

    with restarted(filesystem_enabled=True) as client:
        created = client.post("/api/admin/filesystem/namespaces", json={"name": "Kept", "groups": []})
        assert created.status_code in (200, 201), created.text
        home = client.post("/api/me/filesystem/home")
        assert home.status_code == 200, home.text
    stored = sorted(path.name for path in tmp_path.rglob("*") if path.is_file())

    with restarted(filesystem_enabled=False) as client:
        assert client.get("/api/admin/filesystem/namespaces").status_code == 404
        assert client.post("/api/me/filesystem/home").status_code == 404
        assert client.get("/api/admin/groups").status_code == 200
    assert sorted(path.name for path in tmp_path.rglob("*") if path.is_file()) == stored

    with restarted(filesystem_enabled=True) as client:
        namespaces = client.get("/api/admin/filesystem/namespaces").json()["namespaces"]
        assert [namespace["id"] for namespace in namespaces if namespace["name"] == "Kept"] == [created.json()["id"]]
        assert client.post("/api/me/filesystem/home").json() == home.json()
