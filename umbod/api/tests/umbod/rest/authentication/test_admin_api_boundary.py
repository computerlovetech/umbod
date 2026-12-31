import json
from collections.abc import Iterator
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from umbod.rest.main import create_app
from umbod.rest.settings import APISettings


@pytest.fixture
def client() -> Iterator[TestClient]:
    settings = APISettings(
        rest={"metrics_enabled": False},
        admin_authentication={
            "mode": "jwt",
            "environment": "development",
            "jwt_header_name": "Authorization",
        },
        endpoints={"site_base_url": "https://site.example.com"},
        cors={"origins": ["https://spa.example.com", "*"]},
    )
    with TestClient(create_app(settings)) as transport:
        yield transport


@pytest.fixture
def bearer_headers() -> dict[str, str]:
    token = json.dumps({
        "signature": "trusted",
        "claims": {
            "sub": "admin-123",
            "email": "admin@example.com",
            "name": "Admin",
            "groups": ["umbod-admins"],
        },
    })
    return {"Authorization": f"Bearer {token}"}


def test_canonical_api_returns_authenticated_identity(
    client: TestClient, bearer_headers: dict[str, str]
) -> None:
    response = client.get("/api/me/profile", headers=bearer_headers)
    assert response.status_code == 200
    assert response.json()["user"]["id"] == "admin-123"
    assert response.json()["user"]["email"] == "admin@example.com"
    assert response.json()["capabilities"] == {"administration": True}


@pytest.mark.parametrize("membership,status", [(None, 401), ("umbod-users", 403)])
def test_canonical_api_requires_admin_authentication(
    client: TestClient, membership: str | None, status: int, subtests: pytest.Subtests,
) -> None:
    headers = {} if membership is None else {
        "Authorization": "Bearer " + json.dumps({
            "signature": "trusted", "claims": {"groups": [membership]},
        }),
    }
    for route in (
        "/groups", "/permissions/assignable-targets", f"/permissions/targets/group/{'a' * 32}/connector-grants",
        "/overview", "/docs", "/openapi.json",
    ):
        with subtests.test(route=route):
            assert client.get(f"/api/admin{route}", headers=headers).status_code == status


def test_canonical_api_persists_authenticated_mutations(
    client: TestClient, bearer_headers: dict[str, str]
) -> None:
    response = client.post("/api/admin/groups", json={"group_id": "test-group"}, headers=bearer_headers)
    assert response.status_code == 204
    response = client.get("/api/admin/groups", headers=bearer_headers)
    assert response.status_code == 200
    [group] = response.json()["groups"]
    assert group == {
        "group_id": "test-group", "label": "test-group", "description": "", "revision": 1,
        "instance_id": group["instance_id"],
    }


@pytest.fixture
def team_instance(client: TestClient, bearer_headers: dict[str, str]) -> str:
    client.post("/api/admin/groups", json={"group_id": "team"}, headers=bearer_headers).raise_for_status()
    [team] = client.get("/api/admin/groups", headers=bearer_headers).json()["groups"]
    return team["instance_id"]


def test_authenticated_admin_can_read_group_grants(
    client: TestClient, bearer_headers: dict[str, str], team_instance: str,
) -> None:
    response = client.get(
        f"/api/admin/permissions/targets/group/{team_instance}/connector-grants", headers=bearer_headers,
    )

    assert response.status_code == 200
    assert response.json() == {
        "target": {"kind": "group", "target_id": team_instance},
        "group_id": "team", "connectors": [], "direct": [],
    }


def test_openapi_and_docs_use_canonical_mount_prefix(
    client: TestClient, bearer_headers: dict[str, str]
) -> None:
    response = client.get("/api/admin/openapi.json", headers=bearer_headers)
    assert response.status_code == 200
    assert response.json()["servers"] == [{"url": "/api/admin"}]
    assert "/overview" in response.json()["paths"]
    docs = client.get("/api/admin/docs", headers=bearer_headers)
    assert docs.status_code == 200
    assert "/api/admin/openapi.json" in docs.text


def test_system_alias_is_equivalent_and_public(client: TestClient) -> None:
    original = client.get("/system/health")
    alias = client.get("/api/system/health")
    assert original.status_code == alias.status_code == 200
    assert original.json() == alias.json()


def test_system_alias_does_not_expose_internal_routes(
    client: TestClient, bearer_headers: dict[str, str], subtests: pytest.Subtests,
) -> None:
    for route in ("/events", "/docs", "/openapi.json"):
        with subtests.test(route=route):
            assert client.get(f"/api/system{route}").status_code == 401
            assert client.get(f"/api/system{route}", headers=bearer_headers).status_code == 404


def test_openapi_respects_upstream_asgi_root_prefix(client: TestClient, bearer_headers: dict[str, str]) -> None:
    with closing(TestClient(client.app, root_path="/gateway")) as prefixed:
        response = prefixed.get("/gateway/api/admin/openapi.json", headers=bearer_headers)
        assert response.status_code == 200
        assert response.json()["servers"] == [{"url": "/gateway/api/admin"}]
        docs = prefixed.get("/gateway/api/admin/docs", headers=bearer_headers)
        assert "/gateway/api/admin/openapi.json" in docs.text


def test_group_grant_read_is_not_cacheable_under_an_upstream_prefix(
    client: TestClient, bearer_headers: dict[str, str], team_instance: str,
) -> None:
    with closing(TestClient(client.app, root_path="/gateway")) as prefixed:
        response = prefixed.get(
            f"/gateway/api/admin/permissions/targets/group/{team_instance}/connector-grants",
            headers=bearer_headers,
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "origin,marker,method",
    [
        (None, None, "POST"),
        (None, None, "PUT"),
        (None, None, "PATCH"),
        (None, None, "DELETE"),
        (None, "1", "POST"),
        ("https://site.example.com", None, "POST"),
        ("https://site.example.com", "0", "POST"),
        ("https://attacker.example.com", "1", "POST"),
        ("null", "1", "POST"),
        ("*", "1", "POST"),
        ("https://site.example.com.attacker.example.com", "1", "POST"),
    ],
)
def test_cookie_mutations_reject_untrusted_requests_before_execution(
    client: TestClient, bearer_headers: dict[str, str],
    method: str, origin: str | None, marker: str | None,
) -> None:
    headers = {**bearer_headers, "Cookie": "gateway=session"}
    if origin is not None:
        headers["Origin"] = origin
    if marker is not None:
        headers["X-Umbod-Web-Request"] = marker
    path, body = {
        "POST": ("/api/admin/groups", {"group_id": "blocked"}),
        "PUT": ("/api/admin/groups", {
            "group_id": "blocked", "label": "Blocked", "description": "", "expected_revision": 1,
        }),
        "PATCH": (f"/api/admin/permissions/targets/group/{'a' * 32}/connector-grants", {
            "operation": "patch_connectors",
            "connectors": [{"connector_id": "unused", "permission_status": "disabled"}],
        }),
        "DELETE": ("/api/admin/filesystem/namespaces/00000000-0000-4000-8000-000000000001", {}),
    }[method]
    response = client.request(method, path, json=body, headers=headers)
    assert response.status_code == 403
    assert client.get("/api/admin/groups", headers=bearer_headers).json() == {"groups": []}


@pytest.mark.parametrize("origin", ["https://site.example.com", "https://spa.example.com"])
def test_cookie_mutation_accepts_explicit_origin_and_marker(
    client: TestClient, bearer_headers: dict[str, str], origin: str
) -> None:
    headers = {**bearer_headers, "Cookie": "gateway=session", "Origin": origin, "X-Umbod-Web-Request": "1"}
    response = client.post("/api/admin/groups", json={"group_id": "allowed"}, headers=headers)
    assert response.status_code == 204


@pytest.mark.parametrize("method,route", [("GET", "/groups"), ("HEAD", "/openapi.json"), ("OPTIONS", "/groups")])
def test_cookie_safe_methods_do_not_require_origin_or_marker(
    client: TestClient, bearer_headers: dict[str, str], method: str, route: str
) -> None:
    response = client.request(method, f"/api/admin{route}", headers={**bearer_headers, "Cookie": "gateway=session"})
    assert response.status_code != 403


def test_cross_origin_bearer_preflight_keeps_credentials_disabled(client: TestClient) -> None:
    response = client.options("/api/admin/groups", headers={
        "Origin": "https://spa.example.com",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "Authorization,X-Umbod-Web-Request",
    })
    assert response.status_code == 200
    assert "access-control-allow-credentials" not in response.headers
