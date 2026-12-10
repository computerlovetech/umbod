from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.core.filesystem.models import AccessGrant, Principal, PrincipalType
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from umbod.rest.main import create_app
from umbod.rest.settings import APISettings


def group_record(group_id: str) -> dict[str, object]:
    return {"group_id": group_id, "label": group_id, "description": "", "revision": 1}


@pytest.fixture(autouse=True)
def connector_availability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "availability.json"
    path.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(path))


@pytest.fixture
def client() -> Iterator[TestClient]:
    settings = APISettings(
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        connector_store={"type": "inmemory"},
        rest={"metrics_enabled": False},
    )
    with TestClient(
        create_app(settings=settings, connector_registrations=[])
    ) as client:
        yield client


def test_shared_registration_is_exact_idempotent_and_legacy_visible(
    client: TestClient,
) -> None:
    assert client.get("/api/admin/groups").json() == {"groups": []}
    for group_id in (" Team ", "team", "Team", " Team "):
        response = client.post("/api/admin/groups", json={"group_id": group_id})
        assert response.status_code == 204
        assert response.content == b""
    expected = {
        "groups": [group_record(value) for value in (" Team ", "Team", "team")]
    }
    assert client.get("/api/admin/groups").json() == expected
    assert client.get("/api/admin/permissions/groups").json() == {
        "groups": [{"group_id": value} for value in (" Team ", "Team", "team")]
    }
    grants = client.get("/api/admin/permissions/group-grants", params={"group_id": "team"})
    assert grants.status_code == 200
    assert grants.json() == {"group_id": "team", "resource_kind": "all", "grants": []}


def test_legacy_registration_and_deletion_use_shared_catalogue(
    client: TestClient,
) -> None:
    response = client.post("/api/admin/mcp-permissions/groups/legacy", follow_redirects=False)
    assert response.status_code == 200
    assert response.json()["status"] == "applied"
    assert client.get("/api/admin/groups").json() == {
        "groups": [group_record("legacy")]
    }
    assert client.delete("/api/admin/mcp-permissions/groups/legacy", follow_redirects=False).status_code == 200
    assert client.get("/api/admin/groups").json() == {"groups": []}
    assert client.delete("/api/admin/groups/unknown").status_code == 204


@pytest.mark.parametrize("group_id", [".", "..", "a/../b", " spaced/group "])
def test_body_deletion_and_query_permissions_preserve_exact_identifiers(
    client: TestClient, group_id: str
) -> None:
    assert (
        client.post("/api/admin/groups", json={"group_id": group_id}).status_code == 204
    )
    detail = client.get(
        "/api/admin/permissions/group-grants", params={"group_id": group_id}
    )
    assert detail.status_code == 200
    assert detail.json() == {
        "group_id": group_id,
        "resource_kind": "all",
        "grants": [],
    }
    update = client.put(
        "/api/admin/permissions/group-permissions",
        params={"group_id": group_id},
        json={
            "connectors": [{"connector_id": "absent", "permission_status": "disabled"}]
        },
    )
    assert update.status_code == 200
    assert update.json()["group_id"] == group_id
    assert client.get("/api/admin/groups").json() == {
        "groups": [group_record(group_id)]
    }
    assert (
        client.request(
            "DELETE", "/api/admin/groups", json={"group_id": group_id}
        ).status_code
        == 204
    )
    assert client.get("/api/admin/groups").json() == {"groups": []}


def test_observed_empty_identifier_supports_query_reads_and_body_deletion(
    client: TestClient,
) -> None:
    root = client.app
    if not isinstance(root, FastAPI):
        raise TypeError("Expected a FastAPI application")
    admin = next(
        route.app for route in root.routes
        if isinstance(route, Mount) and route.path == "/api/admin"
    )
    access_controls: list[DatabaseAccessControl] = []

    def capture_access_control(request: Request) -> ConnectorApiDependencyFactories:
        factories = get_connector_api_dependency_factories(request)
        access_controls.append(DatabaseAccessControl(factories.persistence_runtime.database))
        return factories

    admin.dependency_overrides[get_connector_api_dependency_factories] = capture_access_control
    client.get("/api/admin/groups").raise_for_status()
    policies = access_controls[0]
    grant = AccessGrant(
        node_id=uuid4(),
        principal=Principal(type=PrincipalType.GROUP, issuer="", id=""),
        permissions=set(),
        recursive=False,
    )
    client.portal.call(policies.add_grant, grant)
    assert client.get("/api/admin/groups").json() == {"groups": [group_record("")]}
    detail = client.get(
        "/api/admin/permissions/group-grants", params={"group_id": ""}
    )
    assert detail.status_code == 200
    assert detail.json() == {
        "group_id": "",
        "resource_kind": "all",
        "grants": [],
    }
    assert (
        client.request(
            "DELETE", "/api/admin/groups", json={"group_id": ""}
        ).status_code
        == 409
    )
    client.portal.call(policies.remove_grant, grant.node_id, grant.principal)
    assert (
        client.request(
            "DELETE", "/api/admin/groups", json={"group_id": ""}
        ).status_code
        == 204
    )
    assert client.get("/api/admin/groups").json() == {"groups": []}


@pytest.mark.parametrize("body_route", [False, True])
def test_metadata_roundtrip_conflict_and_missing(client: TestClient, body_route: bool) -> None:
    group_id = "provider/a/../team" if body_route else "provider/team"
    assert client.post("/api/admin/groups", json={"group_id": group_id, "label": "Team", "description": "Original"}).status_code == 204
    payload = {"label": "Edited", "description": "Saved", "expected_revision": 1}
    path = f"/api/admin/groups/{group_id}"
    if body_route:
        path = "/api/admin/groups"
        payload["group_id"] = group_id
    response = client.put(path, json=payload)
    assert response.status_code == 200
    expected = {"group_id": group_id, "label": "Edited", "description": "Saved", "revision": 2}
    assert response.json() == expected
    payload["label"] = "Stale"
    conflict = client.put(path, json=payload)
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "Group metadata revision is stale"}
    client.post("/api/admin/groups", json={"group_id": group_id})
    missing_path = path if body_route else "/api/admin/groups/missing"
    if body_route:
        payload["group_id"] = "missing"
    missing = client.put(missing_path, json=payload)
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Group not found"}
    assert client.get("/api/admin/groups").json() == {"groups": [expected]}


@pytest.mark.parametrize("payload", [
    {"label": ""}, {"label": "  "}, {"label": "x" * 201},
    {"description": "x" * 2001}, {"expected_revision": 0},
    {"expected_revision": True}, {"expected_revision": "1"},
    {"group_id": "renamed"}, {"issuer": "authority"}, {"permissions": []},
])
def test_metadata_update_rejects_invalid_or_authority_fields(client: TestClient, payload: dict[str, object]) -> None:
    request = {"label": "Team", "description": "", "expected_revision": 1, **payload}
    assert client.put("/api/admin/groups/team", json=request).status_code == 422


@pytest.mark.parametrize("payload", [
    {"label": ""}, {"label": " "}, {"label": "x" * 201}, {"label": None},
    {"description": "x" * 2001}, {"revision": 1}, {"permissions": []},
])
def test_registration_rejects_invalid_metadata(client: TestClient, payload: dict[str, object]) -> None:
    assert client.post("/api/admin/groups", json={"group_id": "team", **payload}).status_code == 422


def test_unknown_permission_reads_do_not_register_groups(client: TestClient) -> None:
    response = client.get("/api/admin/permissions/group-grants", params={"group_id": "unknown"})
    assert response.status_code == 200
    assert response.json() == {"group_id": "unknown", "resource_kind": "all", "grants": []}
    assert client.get("/api/admin/groups").json() == {"groups": []}


def test_path_group_identifier_can_contain_slashes(client: TestClient) -> None:
    group_id = " provider/team "
    assert (
        client.post("/api/admin/groups", json={"group_id": group_id}).status_code == 204
    )
    assert (
        client.delete(f"/api/admin/groups/{quote(group_id, safe='/')}").status_code
        == 204
    )
    assert client.get("/api/admin/groups").json() == {"groups": []}


@pytest.mark.parametrize(
    "payload",
    [
        {"group_id": ""},
        {"group_id": " \n\t"},
        {"group_id": 12},
        {},
        {"group_id": "team", "issuer": "issuer"},
    ],
)
def test_registration_validates_json_body(
    client: TestClient, payload: dict[str, object]
) -> None:
    assert client.post("/api/admin/groups", json=payload).status_code == 422
    assert client.get("/api/admin/groups").json() == {"groups": []}


def test_filesystem_reference_blocks_both_delete_routes(client: TestClient) -> None:
    assert client.post("/api/admin/groups", json={"group_id": "filesystem-only"}).status_code == 204
    response = client.post(
        "/api/admin/filesystem/namespaces",
        json={"name": "Shared", "groups": [{"group_id": "filesystem-only", "access": "read"}]},
    )
    assert response.status_code == 201
    assert client.get("/api/admin/groups").json() == {"groups": [group_record("filesystem-only")]}
    for rejected in (
        client.request("DELETE", "/api/admin/groups", json={"group_id": "filesystem-only"}),
        client.delete("/api/admin/groups/filesystem-only"),
        client.delete("/api/admin/permissions/groups/filesystem-only"),
    ):
        assert rejected.status_code == 409
        assert rejected.json() == {
            "detail": "Remove group permissions and ownership before deleting this group."
        }
    assert client.get("/api/admin/groups").json() == {"groups": [group_record("filesystem-only")]}


def test_stale_namespace_save_does_not_register_rejected_group(client: TestClient) -> None:
    state = client.post("/api/admin/filesystem/namespaces", json={"name": "Shared", "groups": []}).json()
    path = "/api/admin/filesystem/namespaces/" + state["id"]
    command = {"expected_revision": state["revision"], "name": "Shared", "groups": []}
    assert client.put(path, json=command).status_code == 200
    response = client.put(path, json={
        **command, "groups": [{"group_id": "stale-only", "access": "read"}],
    })
    assert response.status_code == 409
    assert client.get("/api/admin/groups").json() == {"groups": []}


@pytest.mark.parametrize(
    "method,path",
    [
        ("post", "/api/admin/groups"),
        ("put", "/api/admin/groups/team"),
        ("put", "/api/admin/groups"),
        ("delete", "/api/admin/groups/team"),
        ("delete", "/api/admin/groups"),
        ("put", "/api/admin/permissions/group-permissions?group_id=."),
    ],
)
def test_cookie_mutations_require_origin_and_marker(
    client: TestClient, method: str, path: str
) -> None:
    response = client.request(
        method,
        path,
        json={"group_id": "team"} if method == "post" else None,
        headers={"Cookie": "session=value"},
    )
    assert response.status_code == 403


def test_unauthenticated_group_routes_reject_requests() -> None:
    settings = APISettings(
        admin_authentication={
            "mode": "jwt",
            "jwks_url": "https://issuer.example/jwks",
            "membership_claim": "groups",
            "required_membership": "admin",
        },
        connector_store={"type": "inmemory"},
        rest={"metrics_enabled": False},
    )
    with TestClient(
        create_app(settings=settings, connector_registrations=[])
    ) as client:
        assert client.get("/api/admin/groups").status_code == 401
        assert (
            client.post("/api/admin/groups", json={"group_id": "team"}).status_code
            == 401
        )
        assert client.delete("/api/admin/groups/team").status_code == 401
        assert client.put("/api/admin/groups/team", json={}).status_code == 401
        assert client.put("/api/admin/groups", json={}).status_code == 401
        assert (
            client.request(
                "DELETE", "/api/admin/groups", json={"group_id": "."}
            ).status_code
            == 401
        )
        assert (
            client.get(
                "/api/admin/permissions/group-grants", params={"group_id": "."}
            ).status_code
            == 401
        )
        assert (
            client.put(
                "/api/admin/permissions/group-permissions",
                params={"group_id": "."},
                json={
                    "connectors": [
                        {"connector_id": "absent", "permission_status": "disabled"}
                    ]
                },
            ).status_code
            == 401
        )
