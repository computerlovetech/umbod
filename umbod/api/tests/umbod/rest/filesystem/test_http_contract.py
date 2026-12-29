from typing import Any
from uuid import uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.core.persistence import Database
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.filesystem.deps import get_filesystem_database

from .http_support import FilesystemHttp, SeededFilesystemHttp

BASE = "/api/me/filesystem"
METADATA = {"content_type": {}, "attributes": {"label": "safe"}}
BODY = {"name": "child", "metadata": METADATA}


def creation_payload(kind: str, body: dict[str, object]) -> dict[str, Any]:
    if kind == "uploads":
        return {"json": {**body, "size_bytes": 0}}
    return {"json": body}


def test_filesystem_openapi_contract(filesystem_unseeded_http: FilesystemHttp, subtests: pytest.Subtests) -> None:
    schema = filesystem_unseeded_http.client.get("/api/me/openapi.json").json()
    paths = schema["paths"]
    assert all("x-umbod-status" not in operation for methods in paths.values() for operation in methods.values())
    with subtests.test(operation="metadata"):
        content = paths["/filesystem/nodes/{node_id}/content"]
        patch = paths["/filesystem/nodes/{node_id}"]["patch"]
        assert {"200", "403", "412", "422", "428"} <= set(patch["responses"])
        assert any(p["name"] == "If-Match" and p["required"] for p in patch["parameters"])
        assert {"get", "put"} <= set(paths["/filesystem/nodes/{node_id}/access"])
        assert {"200", "307"} <= set(content["get"]["responses"])
        children = paths["/filesystem/nodes/{parent_id}/children"]["get"]
        assert [p for p in children["parameters"] if p["in"] == "path"] == [{
            "name": "parent_id", "in": "path", "required": True,
            "schema": {"type": "string", "format": "uuid", "title": "Parent Id"},
        }]
    for operation in (children, paths["/filesystem/shared-with-me"]["get"]):
        query = [p for p in operation["parameters"] if p["in"] == "query"]
        assert [p["name"] for p in query] == ["page_size", "cursor"]
        assert all(not p["required"] for p in query)
        responses = operation["responses"]
        variants = responses["200"]["content"]["application/json"]["schema"]["anyOf"]
        assert {v["$ref"].split("/")[-1] for v in variants} == {
            "ChildrenResponse", "CollectionPage_CallerNodeSummary_",
        }
        assert {"401", "403", "422", "500"} <= responses.keys()
    errors = children["responses"]["422"]["content"]["application/json"]["schema"]["anyOf"]
    assert {v["$ref"].split("/")[-1] for v in errors} == {"HTTPValidationError", "PaginationError"}
    with subtests.test(operation="browse"):
        operation = paths["/filesystem/browse"]["get"]
        assert operation["parameters"] == [{
            "name": "node_id", "in": "query", "required": False,
            "description": "Node to browse; omit to browse personal files.",
            "schema": {"type": "string", "format": "uuid"},
        }]
    with subtests.test(operation="delete"):
        path = paths["/filesystem/nodes/{node_id}"]
        delete = path["delete"]
        assert {"204", "403", "409", "412", "422", "428"} <= set(delete["responses"])
        assert "501" not in delete["responses"]
        assert "204" in path["options"]["responses"]
        conditional = next(p for p in delete["parameters"] if p["name"] == "If-Match")
        assert "quoted positive numeric" in conditional["description"]
        assert conditional["required"] is True
        assert conditional["schema"]["pattern"] == r'^"[1-9][0-9]{0,18}"$'
    with subtests.test(operation="breadcrumbs"):
        operation = paths["/filesystem/nodes/{node_id}/breadcrumbs"]["get"]
        assert "200" in operation["responses"]
        assert "501" not in operation["responses"]
        schemas = schema["components"]["schemas"]
        response = schemas["Breadcrumbs"]
        assert set(response["properties"]) == set(response["required"]) == {"items", "complete"}
        assert response["properties"]["items"]["minItems"] == 1
        assert set(schemas["BreadcrumbItem"]["properties"]) == {"id", "name", "kind"}
        assert schemas["NodeKind"]["enum"] == ["file", "directory"]
    with subtests.test(operation="uploads"):
        begin = paths["/filesystem/nodes/{parent_id}/uploads"]
        assert set(begin) == {"post"}
        assert "201" in begin["post"]["responses"]
        transfer = paths["/filesystem/uploads/{upload_id}/content"]["put"]
        assert set(transfer["requestBody"]["content"]) == {"application/octet-stream"}
        complete = paths["/filesystem/uploads/{upload_id}/complete"]["post"]
        assert "requestBody" not in complete
        assert {"200", "201"} <= set(complete["responses"])
        assert "get" in paths["/filesystem/uploads/{upload_id}"]


def test_personal_namespace_creation_and_private_children(filesystem_http: FilesystemHttp) -> None:
    client = filesystem_http.client
    root = client.get(f"{BASE}/browse").json()["node"]
    response = client.post(f"{BASE}/nodes/{root['id']}/directories", **creation_payload("directories", BODY))
    assert response.status_code == 201
    child = response.json()
    assert child["kind"] == "directory"
    assert child.pop("inheritance") == "inherit"
    assert set(child) == {"id", "parent_id", "name", "kind", "metadata", "created_at", "updated_at", "revision", "permissions", "visible_to"}
    assert child["metadata"] == METADATA
    assert client.get(f"{BASE}/nodes/{child['id']}").json() == child
    assert client.get(f"{BASE}/nodes/{root['id']}/children").json() == {"nodes": [child]}
    bob = {"Authorization": "Bearer bob"}
    assert client.get(f"{BASE}/browse", headers=bob).status_code == 200
    assert client.get(f"{BASE}/nodes/{root['id']}/children", headers=bob).status_code == 403
    denied = client.get(f"{BASE}/nodes/{child['id']}", headers=bob)
    missing = client.get(f"{BASE}/nodes/{uuid4()}", headers=bob)
    assert denied.status_code == missing.status_code == 403
    assert denied.json() == missing.json()
    assert response.headers["cache-control"] == "no-store"
    assert "content" not in child and "key" not in child


@pytest.mark.parametrize("suffix,method", [
    ("/browse?node_id={id}", "GET"), ("/nodes/{id}", "GET"),
    ("/nodes/{id}/children", "GET"),
    ("/nodes/{id}/uploads", "POST"), ("/nodes/{id}/directories", "POST"),
])
def test_all_paths_deny_untrusted_or_ungranted_callers(
    filesystem_http: SeededFilesystemHttp, suffix: str, method: str,
) -> None:
    client = filesystem_http.client
    identifier = filesystem_http.home_id
    path = BASE + suffix.format(id=identifier)
    payload = creation_payload("uploads" if suffix.endswith("/uploads") else "directories", BODY)
    outsider = client.request(method, path, **payload, headers={"Authorization": "Bearer outsider"})
    assert outsider.status_code == 403
    del filesystem_http.app.dependency_overrides[get_caller_context]
    untrusted = client.request(method, path, **payload)
    assert untrusted.status_code == 403
    assert untrusted.json() == outsider.json()
    unauthenticated = client.request(method, path, **payload, headers={"Authorization": ""})
    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("body", [
    {}, {"name": "child"}, {"metadata": METADATA},
    {"name": 12, "metadata": METADATA}, {"name": "child", "metadata": None},
    {**BODY, "owner": "mallory"}, {**BODY, "grants": []},
    {**BODY, "caller": {}}, {**BODY, "content": {"key": "secret"}},
])
def test_creation_rejects_invalid_or_authority_injecting_bodies(
    filesystem_http: SeededFilesystemHttp, body: dict[str, object],
) -> None:
    client = filesystem_http.client
    root_id = filesystem_http.home_id
    response = client.post(f"{BASE}/nodes/{root_id}/directories", json=body)
    assert response.status_code == 422
    assert client.get(f"{BASE}/nodes/{root_id}/children").json() == {"nodes": []}


@pytest.mark.parametrize("field", ["owner", "content", "caller", "grants", "unexpected"])
def test_creation_rejects_nested_metadata_extras(
    filesystem_http: SeededFilesystemHttp, field: str,
) -> None:
    client = filesystem_http.client
    root_id = filesystem_http.home_id
    response = client.post(f"{BASE}/nodes/{root_id}/directories", **creation_payload("directories", {
        **BODY, "metadata": {**METADATA, field: "injected"},
    }))
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "metadata", field]
    assert response.json()["detail"][0]["type"] == "extra_forbidden"
    assert client.get(f"{BASE}/nodes/{root_id}/children").json() == {"nodes": []}


def test_metadata_attributes_remain_arbitrary_data(
    filesystem_http: SeededFilesystemHttp,
) -> None:
    client = filesystem_http.client
    root_id = filesystem_http.home_id
    attributes = {"owner": "not-an-owner", "content": "not-content", "caller": "not-a-caller"}
    response = client.post(f"{BASE}/nodes/{root_id}/directories", **creation_payload("directories", {
        **BODY, "metadata": {**METADATA, "attributes": attributes},
    }))
    assert response.status_code == 201
    assert response.json()["metadata"]["attributes"] == attributes
    bob = client.get(
        f"{BASE}/nodes/{response.json()['id']}", headers={"Authorization": "Bearer bob"},
    )
    assert bob.status_code == 403


@pytest.mark.parametrize("suffix,method", [
    ("/nodes/not-a-uuid", "GET"), ("/nodes/not-a-uuid/children", "GET"),
    ("/nodes/not-a-uuid/uploads", "POST"), ("/nodes/not-a-uuid/directories", "POST"),
])
def test_invalid_uuid_is_framework_validation(
    filesystem_http: FilesystemHttp, suffix: str, method: str,
) -> None:
    response = filesystem_http.client.request(method, BASE + suffix, json=BODY)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)


def test_creation_domain_errors_and_cookie_csrf(filesystem_http: SeededFilesystemHttp) -> None:
    client = filesystem_http.client
    root_id = filesystem_http.home_id
    path = f"{BASE}/nodes/{root_id}/directories"
    blocked = client.post(path, **creation_payload("directories", BODY), headers={"Cookie": "session=present"})
    assert blocked.status_code == 403
    assert client.get(f"{BASE}/nodes/{root_id}/children").json() == {"nodes": []}
    allowed = client.post(path, **creation_payload("directories", BODY), headers={
        "Cookie": "session=present",
        "Origin": str(filesystem_http.runtime.settings.endpoints.site_base_url).rstrip("/"),
        "X-Umbod-Web-Request": "1",
    })
    assert allowed.status_code == 201
    collision = client.post(path, **creation_payload("directories", BODY))
    assert collision.status_code == 409
    assert collision.json()["detail"]["code"] == "filesystem_name_collision"
    invalid = client.post(path, **creation_payload("directories", {**BODY, "name": "a/b"}))
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["code"] == "filesystem_invalid_name"


@pytest.mark.parametrize("filesystem_personal_enabled", [False, True], indirect=True, ids=["personal-disabled", "personal-enabled"])
def test_full_app_mounts_filesystem_with_authentication_csrf_and_openapi(
    filesystem_full_http: FilesystemHttp,
) -> None:
    client = filesystem_full_http.client
    mounts = {route.path for route in filesystem_full_http.root.routes if isinstance(route, Mount)}
    assert {"/api/me", "/api/admin", "/api/filesystem", "/system"} <= mounts
    schema = client.get("/api/me/openapi.json").json()
    assert schema["servers"] == [{"url": "/api/me"}]
    assert "/filesystem/browse" in schema["paths"]
    assert "/uploads/{upload_id}/transfer" in client.get("/api/filesystem/openapi.json").json()["paths"]
    unauthenticated = client.get(BASE + "/browse", headers={"Authorization": ""})
    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["cache-control"] == "no-store"
    blocked = client.post(BASE + f"/nodes/{uuid4()}/directories", json=BODY, headers={
        "Authorization": "", "Cookie": "session=present",
    })
    assert blocked.status_code == 403
    assert blocked.headers["cache-control"] == "no-store"
    del filesystem_full_http.app.dependency_overrides[get_caller_context]
    assert client.get(BASE + "/browse").status_code == 403


def test_filesystem_requests_have_the_child_as_their_asgi_app(filesystem_full_http: FilesystemHttp) -> None:
    seen: list[tuple[object, str]] = []

    def observe_app(request: Request) -> Database:
        seen.append((request.app, request.scope["root_path"]))
        return filesystem_full_http.runtime.persistence_runtime.database

    filesystem_full_http.app.dependency_overrides[get_filesystem_database] = observe_app
    assert filesystem_full_http.client.get(BASE + "/browse").status_code == 200
    assert seen == [(filesystem_full_http.app, BASE)]


def test_full_app_filesystem_sanitizes_unexpected_storage_errors(
    filesystem_full_http: FilesystemHttp,
) -> None:
    def fail_database() -> None:
        raise RuntimeError("private database credentials")

    filesystem_full_http.app.dependency_overrides[get_filesystem_database] = fail_database
    client = TestClient(
        filesystem_full_http.root, raise_server_exceptions=False,
        headers={"Authorization": "Bearer alice"},
    )
    try:
        response = client.get(BASE + "/browse")
    finally:
        client.close()
    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": "internal_server_error", "message": "Request failed."}}
