from collections.abc import Iterator
from typing import get_type_hints
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError

from umbod.config import AdminAuthConfig, AppConfig
from umbod.core.filesystem.namespaces import SaveSharedNamespace, SaveSharedNamespaceDescription
from umbod.rest.filesystem_administration.routes import save_namespace
from umbod.rest.main import create_app


PATH = "/api/admin/filesystem/namespaces"
SAVE_COMMAND = TypeAdapter(get_type_hints(save_namespace)["command"])
SAVE = {"name": "Shared", "groups": [], "expected_revision": 1}
EDIT = {**SAVE, "description": "Edited", "expected_root_revision": 1}
CLEAR = {**EDIT, "description": ""}
MISSING = object()


@pytest.mark.parametrize("body,shape", [
    pytest.param(SAVE, SaveSharedNamespace, id="omit"),
    pytest.param(EDIT, SaveSharedNamespaceDescription, id="edit"),
    pytest.param(CLEAR, SaveSharedNamespaceDescription, id="clear"),
])
def test_save_selects_command_by_description(body: dict[str, object], shape: type[SaveSharedNamespace]) -> None:
    command = SAVE_COMMAND.validate_python(body)
    assert type(command) is shape
    assert command.model_dump() == body


@pytest.mark.parametrize("body,field", [
    pytest.param(SAVE, "expected_revision", id="omit"),
    pytest.param(EDIT, "expected_revision", id="edit"),
    pytest.param(EDIT, "expected_root_revision", id="edit-root"),
    pytest.param(CLEAR, "expected_root_revision", id="clear-root"),
])
@pytest.mark.parametrize("replacement,error_type", [
    pytest.param(MISSING, "missing", id="missing"),
    pytest.param(0, "greater_than_equal", id="zero"),
    pytest.param(-1, "greater_than_equal", id="negative"),
    pytest.param(True, "int_type", id="boolean"),
    pytest.param("1", "int_type", id="string"),
    pytest.param(1.5, "int_type", id="fraction"),
    pytest.param(None, "int_type", id="null"),
])
def test_save_requires_strict_positive_revision(
    body: dict[str, object], field: str,
    replacement: object, error_type: str,
) -> None:
    invalid = body.copy()
    if replacement is MISSING:
        del invalid[field]
    else:
        invalid[field] = replacement

    with pytest.raises(ValidationError) as rejected:
        SAVE_COMMAND.validate_python(invalid)
    assert (field, error_type) in {(error["loc"][-1], error["type"]) for error in rejected.value.errors()}


def test_save_forbids_root_revision_without_description() -> None:
    with pytest.raises(ValidationError) as rejected:
        SAVE_COMMAND.validate_python({**SAVE, "expected_root_revision": 1})

    assert {error["loc"][-1]: error["type"] for error in rejected.value.errors()} == {
        "expected_root_revision": "extra_forbidden",
        "description": "missing",
    }


@pytest.fixture
def namespace_settings() -> AppConfig:
    return AppConfig(rest={"metrics_enabled": False}, connector_store={"type": "inmemory"}, admin_authentication={"mode": "simulation", "simulated_admin": True})


@pytest.fixture
def namespace_client(namespace_settings: AppConfig) -> Iterator[TestClient]:
    with TestClient(create_app(namespace_settings), raise_server_exceptions=False) as client:
        yield client


def test_namespace_management_uses_real_admin_mount_with_optimistic_replacement(namespace_client: TestClient) -> None:
    client = namespace_client
    assert client.get(PATH).json() == {"namespaces": []}
    assert client.post("/api/admin/groups", json={"group_id": "team"}).status_code == 204
    created = client.post(PATH, json={"name": "Shared", "groups": [{"group_id": "team", "access": "read_write"}]})
    assert created.status_code == 201
    assert created.headers["cache-control"] == "no-store"
    view = created.json()
    assert set(view) == {"id", "root_node_id", "name", "revision", "groups", "description", "root_revision"}
    assert view["revision"] == 1
    path = PATH + "/" + view["id"]
    command = {"expected_revision": view["revision"], "name": "Renamed", "groups": []}
    saved = client.put(path, json=command)
    assert saved.status_code == 200
    assert saved.json()["revision"] == 2 and saved.json()["groups"] == []
    stale = client.put(path, json={**command, "name": "Stale"})
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "filesystem_policy_stale"
    listed = client.get(PATH)
    assert listed.json() == {"namespaces": [saved.json()]}
    assert listed.headers["cache-control"] == "no-store"
    visible = client.get("/api/me/filesystem/namespaces")
    assert visible.status_code == 200
    assert [entry["kind"] for entry in visible.json()["namespaces"]] == ["personal"]
    assert client.get("/api/me/filesystem/browse", params={"node_id": view["root_node_id"]}).status_code == 403


def test_namespace_exists_independently_of_groups_and_supports_multiple_group_assignments(namespace_client: TestClient) -> None:
    created = namespace_client.post(PATH, json={"name": "Independent", "groups": []})
    assert created.status_code == 201
    original = created.json()
    assert original["groups"] == []
    for group_id in ("readers", "writers"):
        assert namespace_client.post("/api/admin/groups", json={"group_id": group_id}).status_code == 204
    grants = [{"group_id": "readers", "access": "read"}, {"group_id": "writers", "access": "read_write"}]
    assigned = namespace_client.put(PATH + "/" + original["id"], json={
        "expected_revision": original["revision"], "name": original["name"], "groups": grants,
    })
    assert assigned.status_code == 200
    saved = assigned.json()
    assert saved["id"] == original["id"]
    assert saved["root_node_id"] == original["root_node_id"]
    assert saved["groups"] == grants
    assert namespace_client.get(PATH).json() == {"namespaces": [saved]}


@pytest.mark.parametrize("body", [
    pytest.param({"name": "Shared", "groups": [], "owner": "untrusted"}, id="untrusted-owner"),
    pytest.param({"name": "Shared", "groups": [{"group_id": "unknown", "access": "read"}]}, id="unknown-group"),
])
def test_mounted_namespace_rejects_invalid_create_without_mutation(namespace_client: TestClient, body: dict[str, object]) -> None:
    response = namespace_client.post(PATH, json=body)
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "filesystem_policy_invalid", "message": "Filesystem policy request failed."}}
    assert response.headers["cache-control"] == "no-store"
    assert namespace_client.get(PATH).json() == {"namespaces": []}


@pytest.mark.parametrize("change", [
    pytest.param({"groups": [{"group_id": "unregistered", "access": "read"}]}, id="unknown-group"),
    pytest.param({"expected_root_revision": True}, id="boolean-root-revision"),
])
def test_mounted_namespace_rejects_invalid_save_without_mutation(namespace_client: TestClient, change: dict[str, object]) -> None:
    created = namespace_client.post(PATH, json={"name": "Shared", "description": "Original", "groups": []})
    assert created.status_code == 201
    view = created.json()

    response = namespace_client.put(f"{PATH}/{view['id']}", json={
        "name": "Changed",
        "groups": [],
        "description": "Changed description",
        "expected_revision": view["revision"],
        "expected_root_revision": view["root_revision"],
        **change,
    })

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "filesystem_policy_invalid", "message": "Filesystem policy request failed."}}
    assert response.headers["cache-control"] == "no-store"
    assert namespace_client.get(PATH).json() == {"namespaces": [view]}


def test_description_create_edit_clear_and_omitted_save(namespace_client: TestClient) -> None:
    client = namespace_client
    created = client.post(PATH, json={"name": "Shared", "description": "Original", "groups": []})
    assert created.status_code == 201
    view = created.json()
    assert view["description"] == "Original" and view["root_revision"] >= 1
    path = PATH + "/" + view["id"]
    unchanged = client.put(path, json={"name": view["name"], "groups": [], "expected_revision": view["revision"]})
    assert unchanged.status_code == 200
    current = unchanged.json()
    assert current["description"] == "Original" and current["root_revision"] == view["root_revision"]
    changed = client.put(path, json={"name": "Renamed", "groups": [], "expected_revision": current["revision"], "description": "Edited", "expected_root_revision": current["root_revision"]})
    assert changed.status_code == 200
    current = changed.json()
    assert current["description"] == "Edited" and current["root_revision"] == view["root_revision"] + 1
    cleared = client.put(path, json={"name": current["name"], "groups": [], "expected_revision": current["revision"], "description": "", "expected_root_revision": current["root_revision"]})
    assert cleared.status_code == 200
    assert cleared.json()["description"] == ""
    assert client.get(PATH).json() == {"namespaces": [cleared.json()]}


def test_stale_description_root_revision_returns_conflict(namespace_client: TestClient) -> None:
    created = namespace_client.post(PATH, json={"name": "Shared", "groups": []})
    assert created.status_code == 201
    original = created.json()
    path = f"{PATH}/{original['id']}"
    command = {
        "name": "Shared", "groups": [], "expected_revision": original["revision"],
        "description": "Current", "expected_root_revision": original["root_revision"],
    }
    saved = namespace_client.put(path, json=command)
    assert saved.status_code == 200
    current = saved.json()
    assert current["root_revision"] > original["root_revision"]

    response = namespace_client.put(path, json={**command, "expected_revision": current["revision"], "description": "Stale"})

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "filesystem_policy_stale"
    assert namespace_client.get(PATH).json() == {"namespaces": [current]}


@pytest.mark.parametrize("target_kind", ["unknown", "personal"])
@pytest.mark.parametrize("description_fields", [{}, {"description": "Changed", "expected_root_revision": 1}])
def test_save_requires_an_existing_shared_namespace(
    namespace_client: TestClient, target_kind: str, description_fields: dict[str, object],
) -> None:
    client = namespace_client
    personal = client.get("/api/me/filesystem/namespaces").json()["namespaces"][0]
    target_id = personal["id"] if target_kind == "personal" else str(uuid4())

    response = client.put(f"{PATH}/{target_id}", json={
        "name": "Shared", "groups": [], "expected_revision": 1, **description_fields,
    })

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "filesystem_policy_conflict"
    assert client.get(PATH).json() == {"namespaces": []}
    assert client.get("/api/me/filesystem/namespaces").json()["namespaces"] == [personal]


def test_duplicate_shared_name_is_conflict(namespace_client: TestClient) -> None:
    command = {"name": "Shared", "groups": []}
    assert namespace_client.post(PATH, json=command).status_code == 201
    assert namespace_client.post(PATH, json=command).status_code == 409


@pytest.mark.parametrize("authentication,status", [
    (AdminAuthConfig(mode="jwt"), 401),
    (AdminAuthConfig(mode="simulation", simulated_admin=False), 403),
])
@pytest.mark.parametrize("method", ["GET", "POST", "PUT"])
def test_namespace_administration_requires_admin_membership(
    namespace_settings: AppConfig, authentication: AdminAuthConfig, status: int, method: str,
) -> None:
    settings = namespace_settings.model_copy(update={"admin_authentication": authentication})
    with TestClient(create_app(settings)) as client:
        path = PATH + "/" + str(uuid4()) if method == "PUT" else PATH
        body = {"name": "Shared", "groups": [], "expected_revision": 1}
        response = client.request(method, path, json=body)
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"


def test_namespace_mutations_keep_cookie_csrf_protection(namespace_client: TestClient) -> None:
    command = {"name": "Shared", "groups": []}
    blocked = namespace_client.post(PATH, json=command, headers={"Cookie": "gateway=yes"})
    assert blocked.status_code == 403
    assert namespace_client.get(PATH).json() == {"namespaces": []}
    accepted = namespace_client.post(PATH, json=command, headers={
        "Cookie": "gateway=yes", "Origin": "http://localhost:3010", "X-Umbod-Web-Request": "1",
    })
    assert accepted.status_code == 201


def test_unknown_namespace_storage_failure_is_sanitized(namespace_client: TestClient) -> None:
    from fastapi import FastAPI
    from starlette.routing import Mount

    from umbod.rest.filesystem_administration.deps import get_policy_database

    parent: FastAPI = next(route.app for route in namespace_client.app.routes if isinstance(route, Mount) and route.path == "/api/admin")
    app: FastAPI = next(route.app for route in parent.routes if isinstance(route, Mount) and route.path == "/filesystem")

    def fail_database() -> None:
        raise RuntimeError("private storage credentials")

    app.dependency_overrides[get_policy_database] = fail_database
    response = namespace_client.get(PATH)
    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "filesystem_policy_storage_failure"
    assert response.headers["cache-control"] == "no-store"
    assert "private" not in response.text
