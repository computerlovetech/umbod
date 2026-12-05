from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.core.filesystem.models import AccessGrant, Principal, PrincipalType
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app
from umbod.rest.settings import APISettings

NODE_ID = "894ab745-8260-49c4-9e73-cb35dab8e639"
SUB_APPLICATIONS = ("/api/admin", "/api/me", "/api/install", "/system")
FILESYSTEM_SUB_APPLICATIONS = ("/api/admin", "/api/me")
FILESYSTEM_REQUESTS = [
    ("GET", "/api/me/filesystem/browse"),
    ("GET", "/api/me/filesystem/home"),
    ("GET", "/api/me/filesystem/namespaces"),
    ("GET", "/api/me/filesystem/shared-with-me"),
    ("GET", f"/api/me/filesystem/nodes/{NODE_ID}"),
    ("DELETE", f"/api/me/filesystem/nodes/{NODE_ID}"),
    ("GET", f"/api/me/filesystem/nodes/{NODE_ID}/breadcrumbs"),
    ("GET", f"/api/me/filesystem/nodes/{NODE_ID}/children"),
    ("GET", f"/api/me/filesystem/nodes/{NODE_ID}/content"),
    ("POST", f"/api/me/filesystem/nodes/{NODE_ID}/directories"),
    ("GET", f"/api/me/filesystem/nodes/{NODE_ID}/access"),
    ("POST", f"/api/me/filesystem/nodes/{NODE_ID}/uploads"),
    ("GET", f"/api/me/filesystem/uploads/{NODE_ID}"),
    ("POST", f"/api/me/filesystem/uploads/{NODE_ID}/complete"),
    ("GET", "/api/admin/filesystem/namespaces"),
    ("POST", "/api/admin/filesystem/namespaces"),
    ("PUT", f"/api/admin/filesystem/namespaces/{NODE_ID}"),
    ("DELETE", f"/api/admin/filesystem/namespaces/{NODE_ID}"),
    ("GET", "/api/admin/system-settings/filesystem"),
    ("PATCH", "/api/admin/system-settings/filesystem"),
    ("PUT", f"/api/filesystem/uploads/{NODE_ID}/transfer"),
    ("GET", "/api/filesystem/openapi.json"),
    ("GET", "/api/filesystem/docs"),
]


@pytest.fixture(autouse=True)
def connector_availability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "availability.json"
    path.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(path))


def _client(enabled: bool) -> TestClient:
    settings = APISettings(
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        connector_store={"type": "inmemory"},
        rest={"metrics_enabled": False},
        filesystem={"enabled": enabled},
    )
    return TestClient(create_app(settings=settings, connector_registrations=[]))


@pytest.fixture
def client() -> Iterator[TestClient]:
    with _client(False) as client:
        yield client


@pytest.fixture
def enabled_client() -> Iterator[TestClient]:
    with _client(True) as client:
        yield client


def _factories(client: TestClient) -> ConnectorApiDependencyFactories:
    root = client.app
    if not isinstance(root, FastAPI):
        raise TypeError("Expected a FastAPI application")
    admin = next(route.app for route in root.routes if isinstance(route, Mount) and route.path == "/api/admin")
    captured: list[ConnectorApiDependencyFactories] = []

    def capture(request: Request) -> ConnectorApiDependencyFactories:
        factories = get_connector_api_dependency_factories(request)
        captured.append(factories)
        return factories

    admin.dependency_overrides[get_connector_api_dependency_factories] = capture
    client.get("/api/admin/groups").raise_for_status()
    del admin.dependency_overrides[get_connector_api_dependency_factories]
    return captured[0]


@pytest.mark.parametrize(("method", "path"), FILESYSTEM_REQUESTS)
def test_filesystem_request_is_not_found_without_the_filesystem(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path, json={})

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


@pytest.mark.parametrize(("method", "path"), FILESYSTEM_REQUESTS)
def test_filesystem_request_is_routed_with_the_filesystem(enabled_client: TestClient, method: str, path: str) -> None:
    response = enabled_client.request(method, path, json={})

    assert response.status_code != 404 or response.json() != {"detail": "Not Found"}


@pytest.mark.filterwarnings("ignore:Duplicate Operation ID")
def test_no_served_openapi_schema_describes_the_filesystem(client: TestClient) -> None:
    for mount in SUB_APPLICATIONS:
        response = client.get(f"{mount}/openapi.json")

        assert response.status_code == 200
        assert not any("filesystem" in path for path in response.json()["paths"])
        if mount in FILESYSTEM_SUB_APPLICATIONS:
            assert "filesystem" not in response.text.lower()


def test_enabled_openapi_schemas_describe_the_filesystem(enabled_client: TestClient) -> None:
    admin = enabled_client.get("/api/admin/openapi.json").json()["paths"]
    personal = enabled_client.get("/api/me/openapi.json").json()["paths"]
    transfer = enabled_client.get("/api/filesystem/openapi.json").json()["paths"]

    assert "/filesystem/namespaces" in admin
    assert "/system-settings/filesystem" in admin
    assert "/filesystem/browse" in personal
    assert list(transfer) == ["/uploads/{upload_id}/transfer"]


def test_system_settings_keeps_its_other_sections_without_the_filesystem(client: TestClient) -> None:
    sections = {
        path.removeprefix("/system-settings/").split("/")[0]
        for path in client.get("/api/admin/openapi.json").json()["paths"]
        if path.startswith("/system-settings/")
    }

    assert "filesystem" not in sections
    assert sections
    assert client.get("/api/admin/system-settings/portable-connectors").status_code == 200


def test_requests_construct_no_content_storage_without_the_filesystem(client: TestClient) -> None:
    factories = _factories(client)

    for method, path in FILESYSTEM_REQUESTS:
        client.request(method, path, json={})

    assert "filesystem_content" not in vars(factories)


def test_group_deletion_works_without_the_filesystem(client: TestClient) -> None:
    assert client.post("/api/admin/groups", json={"group_id": "team"}).status_code == 204
    assert client.post("/api/admin/groups", json={"group_id": "provider/team"}).status_code == 204
    assert client.post("/api/admin/groups", json={"group_id": "legacy"}).status_code == 204

    assert client.delete("/api/admin/groups/team").status_code == 204
    assert client.request("DELETE", "/api/admin/groups", json={"group_id": "provider/team"}).status_code == 204
    assert client.delete("/api/admin/permissions/groups/legacy").status_code == 200
    assert client.get("/api/admin/groups").json() == {"groups": []}


def test_dormant_filesystem_grant_still_blocks_group_deletion(client: TestClient) -> None:
    policies = DatabaseAccessControl(_factories(client).persistence_runtime.database)
    grant = AccessGrant(
        node_id=uuid4(),
        principal=Principal(type=PrincipalType.GROUP, issuer="", id="dormant"),
        permissions=set(),
        recursive=False,
    )
    assert client.post("/api/admin/groups", json={"group_id": "dormant"}).status_code == 204
    client.portal.call(policies.add_grant, grant)

    assert client.delete("/api/admin/groups/dormant").status_code == 409
    assert client.request("DELETE", "/api/admin/groups", json={"group_id": "dormant"}).status_code == 409
    assert client.delete("/api/admin/permissions/groups/dormant").status_code == 409

    client.portal.call(policies.remove_grant, grant.node_id, grant.principal)

    assert client.delete("/api/admin/groups/dormant").status_code == 204
    assert client.get("/api/admin/groups").json() == {"groups": []}
