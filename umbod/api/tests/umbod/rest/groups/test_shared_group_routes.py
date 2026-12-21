from collections.abc import Iterator
from pathlib import Path
from unittest.mock import create_autospec
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.core.filesystem.models import AccessGrant, Principal, PrincipalType
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from tests.support.admin_applications import admin_application
from tests.support.connector_grant_http import patch_connector_grants
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from tests.umbod.rest.groups.deletion_review_http import GroupDeletionHttp, REVIEWS
from umbod.core.groups import Group, GroupManagementService
from umbod.rest.groups import router as groups_router
from umbod.rest.groups.deps import get_group_management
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
def group_settings() -> APISettings:
    return APISettings(
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        connector_store={"type": "inmemory"},
        rest={"metrics_enabled": False},
    )


@pytest.fixture
def client(group_settings: APISettings) -> Iterator[TestClient]:
    with TestClient(create_app(settings=group_settings, connector_registrations=[])) as client:
        yield client


@pytest.fixture(scope="module")
def group_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(groups_router, reuse_routes=reuse_admin_routes)


@pytest.fixture
def validation_client(group_routes: FastApiTestApplicationFactory, group_settings: APISettings) -> Iterator[TestClient]:
    with TestClient(admin_application(group_routes.create(), group_settings)) as client:
        yield client


def test_disabled_admin_auth_preserves_complete_reads_but_denies_paging(group_settings: APISettings) -> None:
    settings = group_settings.model_copy(update={
        "admin_authentication": group_settings.admin_authentication.model_copy(update={"mode": "disabled"}),
    })
    with TestClient(create_app(settings, [])) as client:
        assert client.get("/api/admin/groups").json() == {"groups": []}
        denied = client.get("/api/admin/groups?page_size=1")
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"


def test_complete_group_list_has_no_page_limit_or_redundant_reads(client: TestClient) -> None:
    groups = [group_record(str(index)) for index in range(201)]
    management = create_autospec(GroupManagementService, instance=True)
    management.list_groups.return_value = tuple(Group.model_validate(group) for group in groups)

    def provide_management() -> GroupManagementService:
        return management

    assert isinstance(client.app, FastAPI)
    admin = next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/admin")
    admin.dependency_overrides[get_group_management] = provide_management
    assert client.get("/api/admin/groups").json() == {"groups": groups}
    management.list_groups.assert_awaited_once_with()
    management.list_groups.reset_mock()
    page = client.get("/api/admin/groups?page_size=200").json()
    assert page["items"] == groups[:200]
    assert page["page"]["has_more"] is True
    management.list_groups.assert_awaited_once_with()


def test_admin_collection_openapi(client: TestClient) -> None:
    paths = client.get("/api/admin/openapi.json").json()["paths"]
    assert "delete" not in paths["/groups"]
    assert set(paths["/action-reviews"]) == {"post"}
    for path, legacy, item in (
        ("/groups", "GroupListResponse", "Group"),
        ("/skill-sources", "SkillSourceList", "SkillSourceResponse"),
    ):
        operation = paths[path]["get"]
        size, cursor = operation["parameters"]
        assert size["name"] == "page_size" and cursor["name"] == "cursor"
        assert not size["required"] and not cursor["required"]
        assert size["schema"] == {"type": "integer", "minimum": 1, "maximum": 200}
        assert cursor["schema"]["maxLength"] == 256
        responses = operation["responses"]
        assert {"401", "403", "422"} <= responses.keys()
        variants = responses["200"]["content"]["application/json"]["schema"]["anyOf"]
        assert {v["$ref"].split("/")[-1] for v in variants} == {legacy, f"CollectionPage_{item}_"}
    errors = paths["/skill-sources"]["get"]["responses"]["422"]["content"]["application/json"]["schema"]
    assert {v["$ref"].split("/")[-1] for v in errors["anyOf"]} == {"PaginationError", "ValidationFailureResponse"}


def test_invalid_group_query_never_returns_the_complete_list(validation_client: TestClient) -> None:
    response = validation_client.get("/api/admin/groups?page_size=1&page_size=1")
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {
        "code": "validation_error", "issues": [{"path": "query", "code": "invalid_pagination"}],
    }}


def test_groups_page_in_catalogue_order_and_reject_stale_cursors(client: TestClient) -> None:
    path = "/api/admin/groups"
    for name in ("beta", "alpha"):
        assert client.post(path, json={"group_id": name}).status_code == 204
    complete = client.get(path, params={"unused": "ignored"}).json()["groups"]
    first = client.get(path, params={"page_size": 1})
    assert first.headers["cache-control"] == "no-store"
    assert first.json()["items"] == complete[:1]
    params = {"page_size": 1, "cursor": first.json()["page"]["next_cursor"]}
    last = client.get(path, params=params)
    assert last.json() == {"items": complete[1:], "page": {"next_cursor": None, "has_more": False}}
    assert client.post(path, json={"group_id": "gamma"}).status_code == 204
    invalid = client.get(path, params=params)
    assert invalid.status_code == 422
    assert invalid.headers["cache-control"] == "no-store"
    assert invalid.json() == {"detail": {
        "code": "validation_error", "issues": [{"path": "query.cursor", "code": "invalid_cursor"}],
    }}


def test_shared_registration_is_exact_and_idempotent(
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
    grants = client.get("/api/admin/permissions/group-grants", params={"group_id": "team"})
    assert grants.status_code == 200
    assert grants.json() == {"group_id": "team", "resource_kind": "all", "grants": []}


def test_deleting_an_unknown_group_has_no_review(client: TestClient) -> None:
    response = GroupDeletionHttp(client, "unknown").prepare()
    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "group_not_found"}}
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/api/admin/groups").json() == {"groups": []}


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
    patch_connector_grants(client, group_id, {
        "connectors": [{"connector_id": "absent", "permission_status": "disabled"}],
    })
    assert client.get("/api/admin/groups").json() == {
        "groups": [group_record(group_id)]
    }
    GroupDeletionHttp(client, group_id).complete()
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
    assert GroupDeletionHttp(client, "").prepare().status_code == 409
    client.portal.call(policies.remove_grant, grant.node_id, grant.principal)
    GroupDeletionHttp(client, "").complete()
    assert client.get("/api/admin/groups").json() == {"groups": []}


def test_only_the_reviewed_revision_can_be_deleted(client: TestClient) -> None:
    group = {"group_id": " Ops/ ", "label": "Team"}
    client.post("/api/admin/groups", json=group).raise_for_status()
    review = GroupDeletionHttp(client, group["group_id"])
    bypass = client.request("DELETE", "/api/admin/groups", json={"group_id": group["group_id"]}, headers=review.headers)
    assert bypass.status_code == 405
    stale = review.prepare(revision=2)
    assert stale.status_code == 409 and stale.json() == {"detail": {"code": "group_revision_conflict"}}
    prepared = review.prepare().raise_for_status().json()
    assert prepared["target"] == {**group, "revision": 1}
    assert prepared["operation"] == "delete_group" and prepared["mechanism"] == "browser_review"
    assert prepared["receipt"] is None and prepared["status"] == "pending"
    path = f"{REVIEWS}/{prepared['interaction_id']}"
    cancelled = client.post(path + "/decision", headers=review.headers, json={"decision": "cancel"}).json()
    assert cancelled["status"] == "cancelled" and cancelled["receipt"] is None
    assert client.post(path + "/decision", headers=review.headers, json={"decision": "approve"}).json() == cancelled
    assert client.get(path).json() == cancelled
    assert client.get("/api/admin/groups").json()["groups"] == [{**group, "description": "", "revision": 1}]


def test_group_review_requires_a_strict_target_and_revision(client: TestClient) -> None:
    review = GroupDeletionHttp(client, "team")
    target = {"operation": "delete_group", "group_id": "team", "expected_revision": 1}
    for change in (
        {"expected_revision": True}, {"expected_revision": "1"}, {"expected_revision": 0},
        {"operation": "delete_connector"}, {"instance_id": "private-value"}, {"decision": "approve"},
    ):
        response = client.post(REVIEWS, headers=review.headers, json={**target, **change})
        assert response.status_code == 422
        assert response.json() == {"detail": {"code": "invalid_action_review_request"}}


def test_metadata_roundtrip_conflict_and_missing(client: TestClient) -> None:
    group_id = "provider/a/../team"
    assert client.post("/api/admin/groups", json={"group_id": group_id, "label": "Team", "description": "Original"}).status_code == 204
    payload = {"group_id": group_id, "label": "Edited", "description": "Saved", "expected_revision": 1}
    path = "/api/admin/groups"
    response = client.put(path, json=payload)
    assert response.status_code == 200
    expected = {"group_id": group_id, "label": "Edited", "description": "Saved", "revision": 2}
    assert response.json() == expected
    payload["label"] = "Stale"
    conflict = client.put(path, json=payload)
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "Group metadata revision is stale"}
    client.post("/api/admin/groups", json={"group_id": group_id})
    missing = client.put(path, json={**payload, "group_id": "missing"})
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Group not found"}
    assert client.get("/api/admin/groups").json() == {"groups": [expected]}


@pytest.mark.parametrize("payload", [
    {"label": ""}, {"label": "  "}, {"label": "x" * 201},
    {"description": "x" * 2001}, {"expected_revision": 0},
    {"expected_revision": True}, {"expected_revision": "1"},
    {"group_id": 12}, {"issuer": "authority"}, {"permissions": []},
])
def test_metadata_update_rejects_invalid_or_authority_fields(validation_client: TestClient, payload: dict[str, object]) -> None:
    request = {"group_id": "team", "label": "Team", "description": "", "expected_revision": 1, **payload}
    assert validation_client.put("/api/admin/groups", json=request).status_code == 422


@pytest.mark.parametrize("payload", [
    {"label": ""}, {"label": " "}, {"label": "x" * 201}, {"label": None},
    {"description": "x" * 2001}, {"revision": 1}, {"permissions": []},
])
def test_registration_rejects_invalid_metadata(validation_client: TestClient, payload: dict[str, object]) -> None:
    assert validation_client.post("/api/admin/groups", json={"group_id": "team", **payload}).status_code == 422


def test_mounted_registration_rejects_injected_permissions_without_creating_group(client: TestClient) -> None:
    response = client.post("/api/admin/groups", json={"group_id": "team", "permissions": ["admin"]})
    assert response.status_code == 422
    assert client.get("/api/admin/groups").json() == {"groups": []}


def test_unknown_permission_reads_do_not_register_groups(client: TestClient) -> None:
    response = client.get("/api/admin/permissions/group-grants", params={"group_id": "unknown"})
    assert response.status_code == 200
    assert response.json() == {"group_id": "unknown", "resource_kind": "all", "grants": []}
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
    validation_client: TestClient, payload: dict[str, object]
) -> None:
    assert validation_client.post("/api/admin/groups", json=payload).status_code == 422
    assert validation_client.get("/api/admin/groups").json() == {"groups": []}


def test_filesystem_reference_blocks_group_deletion(client: TestClient) -> None:
    assert client.post("/api/admin/groups", json={"group_id": "filesystem-only"}).status_code == 204
    response = client.post(
        "/api/admin/filesystem/namespaces",
        json={"name": "Shared", "groups": [{"group_id": "filesystem-only", "access": "read"}]},
    )
    assert response.status_code == 201
    assert client.get("/api/admin/groups").json() == {"groups": [group_record("filesystem-only")]}
    rejected = GroupDeletionHttp(client, "filesystem-only").prepare()
    assert rejected.status_code == 409
    assert rejected.json() == {"detail": {"code": "group_in_use"}}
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
        ("put", "/api/admin/groups"),
        ("patch", "/api/admin/permissions/group-grants?group_id=."),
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
        assert client.put("/api/admin/groups", json={}).status_code == 401
        assert GroupDeletionHttp(client, ".").prepare().status_code == 404
        assert (
            client.get(
                "/api/admin/permissions/group-grants", params={"group_id": "."}
            ).status_code
            == 401
        )
        assert (
            client.patch(
                "/api/admin/permissions/group-grants",
                params={"group_id": "."},
                json={
                    "operation": "patch_connectors",
                    "connectors": [
                        {"connector_id": "absent", "permission_status": "disabled"}
                    ]
                },
            ).status_code
            == 401
        )
