from collections.abc import Iterator
from unittest.mock import create_autospec
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceAccessChange, SharedNamespaceView
from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.persistence import Database, TransactionMode
from umbod.infrastructure import create_filesystem_namespace_management
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.core.filesystem.models import AccessGrant, Principal, PrincipalType
from tests.support.filesystem.sharing_policy import seed_legacy_grant
from umbod.core.filesystem.stores.schema import GRANT_TABLE
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from tests.support.admin_applications import admin_application
from tests.support.connector_grant_http import patch_connector_grants
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from tests.umbod.rest.groups.deletion_review_http import GroupDeletionHttp, REVIEWS
from umbod.core.groups.models import GroupCatalogueEntry
from umbod.core.groups.ports import GroupCatalogueReader
from umbod.rest.groups import router as groups_router
from umbod.rest.groups.deps import get_group_catalogue
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.settings import APISettings


def assert_empty_connectors(client: TestClient, group_id: str, instance_id: str) -> None:
    detail = client.get(f"/api/admin/permissions/targets/group/{instance_id}/connector-grants")
    assert detail.status_code == 200
    assert detail.json() == {
        "target": {"kind": "group", "target_id": instance_id},
        "group_id": group_id,
        "connectors": [],
        "direct": [],
    }


def group_record(group_id: str) -> dict[str, object]:
    return {"group_id": group_id, "label": group_id, "description": "", "revision": 1}


@pytest.fixture
def group_settings() -> APISettings:
    return APISettings(
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        connector_store={"type": "inmemory"},
        rest={"metrics_enabled": False},
    )


@pytest.fixture
def client(group_settings: APISettings) -> Iterator[TestClient]:
    with TestClient(create_app(settings=group_settings)) as client:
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
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/admin/groups").json() == {"groups": []}
        denied = client.get("/api/admin/groups?page_size=1")
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"


def test_complete_group_list_has_no_page_limit_or_redundant_reads(client: TestClient) -> None:
    groups = [{**group_record(str(index)), "instance_id": uuid4().hex} for index in range(201)]
    catalogue = create_autospec(GroupCatalogueReader, instance=True)
    catalogue.list_catalogue.return_value = tuple(GroupCatalogueEntry.model_validate(group) for group in groups)

    def provide_catalogue() -> GroupCatalogueReader:
        return catalogue

    assert isinstance(client.app, FastAPI)
    admin = next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/admin")
    admin.dependency_overrides[get_group_catalogue] = provide_catalogue
    assert client.get("/api/admin/groups").json() == {"groups": groups}
    catalogue.list_catalogue.assert_awaited_once_with()
    catalogue.list_catalogue.reset_mock()
    page = client.get("/api/admin/groups?page_size=200").json()
    assert page["items"] == groups[:200]
    assert page["page"]["has_more"] is True
    catalogue.list_catalogue.assert_awaited_once_with()


def test_admin_collection_openapi(client: TestClient) -> None:
    paths = client.get("/api/admin/openapi.json").json()["paths"]
    assert "delete" not in paths["/groups"]
    assert "/tokens/agents/group-options" not in paths
    assert set(paths["/action-reviews"]) == {"post"}
    for path, legacy, item in (
        ("/groups", "GroupListResponse", "GroupCatalogueEntry"),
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


@pytest.mark.parametrize("change", ["register", "recreate"])
def test_groups_page_in_catalogue_order_and_reject_stale_cursors(client: TestClient, change: str) -> None:
    path = "/api/admin/groups"
    names = ("A / B+C", "a" * 32)
    for name in reversed(names):
        assert client.post(path, json={"group_id": name}).status_code == 204
    complete = client.get(path, params={"unused": "ignored"}).json()["groups"]
    assert [entry["group_id"] for entry in complete] == list(names)
    assert len({entry["instance_id"] for entry in complete}) == len(names)
    assert all(entry["instance_id"] != entry["group_id"] for entry in complete)
    first = client.get(path, params={"page_size": 1})
    assert first.headers["cache-control"] == "no-store"
    assert first.json()["items"] == complete[:1]
    params = {"page_size": 1, "cursor": first.json()["page"]["next_cursor"]}
    last = client.get(path, params=params)
    assert last.json() == {"items": complete[1:], "page": {"next_cursor": None, "has_more": False}}
    if change == "recreate":
        GroupDeletionHttp(client, names[1]).complete()
        assert client.post(path, json={"group_id": names[1]}).status_code == 204
        replacement = client.get(path).json()["groups"][1]
        assert replacement["instance_id"] != complete[1]["instance_id"]
        assert replacement == {**complete[1], "instance_id": replacement["instance_id"]}
    else:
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
    groups = client.get("/api/admin/groups").json()["groups"]
    assert [GroupCatalogueEntry.model_validate(entry).to_group().model_dump() for entry in groups] == [
        group_record(value) for value in (" Team ", "Team", "team")
    ]
    assert_empty_connectors(client, "team", groups[-1]["instance_id"])


def test_deleting_an_unknown_group_has_no_review(client: TestClient) -> None:
    response = GroupDeletionHttp(client, "unknown").prepare()
    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "group_not_found"}}
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/api/admin/groups").json() == {"groups": []}


@pytest.mark.parametrize("group_id", [".", "..", "a/../b", " spaced/group "])
def test_body_deletion_and_instance_permissions_preserve_exact_identifiers(
    client: TestClient, group_id: str
) -> None:
    assert (
        client.post("/api/admin/groups", json={"group_id": group_id}).status_code == 204
    )
    [group] = client.get("/api/admin/groups").json()["groups"]
    assert_empty_connectors(client, group_id, group["instance_id"])
    patch_connector_grants(client, group_id, {
        "connectors": [{"connector_id": "absent", "permission_status": "disabled"}],
    })
    assert client.get("/api/admin/groups").json() == {
        "groups": [{**group_record(group_id), "instance_id": group["instance_id"]}]
    }
    GroupDeletionHttp(client, group_id).complete()
    assert client.get("/api/admin/groups").json() == {"groups": []}


@pytest.fixture
def group_database(client: TestClient) -> Database:
    root = client.app
    if not isinstance(root, FastAPI):
        raise TypeError("Expected a FastAPI application")
    admin = next(
        route.app for route in root.routes
        if isinstance(route, Mount) and route.path == "/api/admin"
    )
    databases: list[Database] = []

    def capture_database(request: Request) -> ConnectorApiDependencyFactories:
        factories = get_connector_api_dependency_factories(request)
        databases.append(factories.persistence_runtime.database)
        return factories

    admin.dependency_overrides[get_connector_api_dependency_factories] = capture_database
    client.get("/api/admin/groups").raise_for_status()
    return databases[0]


@pytest.mark.asyncio
async def test_observed_empty_identifier_supports_instance_reads_and_body_deletion(
    group_settings: APISettings,
) -> None:
    runtime = create_inmemory_runtime()
    await runtime.database.ensure_schema((GRANT_TABLE,))
    grant = AccessGrant(
        node_id=uuid4(),
        principal=Principal(type=PrincipalType.GROUP, issuer="", id=""),
        permissions=set(),
        recursive=False,
    )
    async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await seed_legacy_grant(session, grant)
    policies = DatabaseAccessControl(runtime.database)
    factories = ConnectorApiDependencyFactories.from_settings(group_settings, runtime)
    with TestClient(create_app_with_dependency_factories(factories)) as client:
        [group] = client.get("/api/admin/groups").json()["groups"]
        assert group == {**group_record(""), "instance_id": group["instance_id"]}
        assert_empty_connectors(client, "", group["instance_id"])
        assert GroupDeletionHttp(client, "").prepare().status_code == 409
        client.portal.call(policies.remove_grant, grant.node_id, grant.principal)
        GroupDeletionHttp(client, "").complete()
        assert client.get("/api/admin/groups").json() == {"groups": []}


def test_only_the_reviewed_revision_can_be_deleted(client: TestClient) -> None:
    group = {"group_id": " Ops/ ", "label": "Team"}
    client.post("/api/admin/groups", json=group).raise_for_status()
    [original] = client.get("/api/admin/groups").json()["groups"]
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
    assert client.get("/api/admin/groups").json()["groups"] == [original]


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
    [original] = client.get(path).json()["groups"]
    response = client.put(path, json=payload)
    assert response.status_code == 200
    expected = {"group_id": group_id, "label": "Edited", "description": "Saved", "revision": 2}
    assert response.json() == expected
    payload["label"] = "Stale"
    conflict = client.put(path, json=payload)
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "Group metadata revision is stale"}
    missing = client.put(path, json={**payload, "group_id": "missing"})
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Group not found"}
    assert client.get("/api/admin/groups").json() == {"groups": [{**expected, "instance_id": original["instance_id"]}]}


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
    response = client.get(f"/api/admin/permissions/targets/group/{uuid4().hex}/connector-grants")
    assert response.status_code == 404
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


def test_filesystem_reference_blocks_group_deletion(
    client: TestClient, group_database: Database, group_settings: APISettings,
) -> None:
    assert client.post("/api/admin/groups", json={"group_id": "filesystem-only"}).status_code == 204
    management = create_filesystem_namespace_management(
        database=group_database, issuer=filesystem_managed_issuer(group_settings),
    )
    [group] = client.get("/api/admin/groups").json()["groups"]
    command = CreateSharedNamespace(name="Shared", access_changes=[NamespaceAccessChange(group_id="filesystem-only", instance_id=group["instance_id"], access="read")])
    assert isinstance(client.portal.call(management.create, command), SharedNamespaceView)
    assert group == {**group_record("filesystem-only"), "instance_id": group["instance_id"]}
    rejected = GroupDeletionHttp(client, "filesystem-only").prepare()
    assert rejected.status_code == 409
    assert rejected.json() == {"detail": {"code": "group_in_use"}}
    assert client.get("/api/admin/groups").json() == {"groups": [group]}


@pytest.mark.parametrize("field", ["groups", "access_changes"])
def test_namespace_save_rejects_grants_before_revision_check(client: TestClient, field: str) -> None:
    assert client.post("/api/admin/filesystem/namespaces", json={"name": "Shared", field: []}).status_code == 422
    state = client.post("/api/admin/filesystem/namespaces", json={"name": "Shared"}).json()
    path = "/api/admin/filesystem/namespaces/" + state["id"]
    command = {"expected_revision": state["revision"], "name": "Renamed"}
    assert client.put(path, json=command).status_code == 200
    response = client.put(path, json={
        **command, field: [],
    })
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "filesystem_policy_invalid"
    assert client.get("/api/admin/groups").json() == {"groups": []}


@pytest.mark.parametrize(
    "method,path",
    [
        ("post", "/api/admin/groups"),
        ("put", "/api/admin/groups"),
        ("patch", f"/api/admin/permissions/targets/group/{'a' * 32}/connector-grants"),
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
        create_app(settings=settings)
    ) as client:
        assert client.get("/api/admin/groups").status_code == 401
        assert (
            client.post("/api/admin/groups", json={"group_id": "team"}).status_code
            == 401
        )
        assert client.put("/api/admin/groups", json={}).status_code == 401
        assert GroupDeletionHttp(client, ".").prepare().status_code == 404
        path = f"/api/admin/permissions/targets/group/{uuid4().hex}/connector-grants"
        assert client.get(path).status_code == 401
        assert (
            client.patch(
                path,
                json={
                    "operation": "patch_connectors",
                    "connectors": [
                        {"connector_id": "absent", "permission_status": "disabled"}
                    ]
                },
            ).status_code
            == 401
        )
