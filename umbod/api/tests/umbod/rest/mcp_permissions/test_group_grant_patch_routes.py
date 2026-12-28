from collections.abc import Iterator
from typing import Literal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.capability_operations import activate
from tests.support.explicit_group_grants import register_group_instance
from tests.umbod.rest.groups.deletion_review_http import GroupDeletionHttp
from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.rest.authentication.authorization import JwtClaims, JwtVerificationError
from tests.umbod.rest.mcp_permissions.assignable_support import discover_shared_tools
from tests.umbod.rest.user_catalogue.managed_inventory import publish_managed_inventory
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories


_GRANTS = "/api/admin/permissions/group-grants"
_GROUPS = "/api/admin/groups"
_NAMESPACES = "/api/admin/filesystem/namespaces"
_ADMIN = {"Authorization": "Bearer test-grant-administrator"}
_GROUP = {"group_id": " Ops/Team +% "}


class TestDeploymentVerifier:
    __test__ = False

    def verify(self, token: str) -> JwtClaims:
        if token != "test-grant-administrator":
            raise JwtVerificationError("Unexpected credential")
        return JwtClaims(claims={"iss": "https://identity.example/", "sub": "admin", "groups": ["umbod-admins"]})


@pytest.fixture
def grant_runtime() -> PersistenceRuntime:
    return create_inmemory_runtime()


@pytest.fixture
def grant_client(
    grant_runtime: PersistenceRuntime,
    request: pytest.FixtureRequest,
) -> Iterator[TestClient]:
    config = AppConfig(
        runtime={"profile": "production", "auth": "auth0"},
        mcp={"tool_exposure_default_mode": "code_mode"},
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={
            "mode": "jwt",
            "environment": "production",
            "jwks_url": "https://identity.example/jwks",
        },
        oidc={"issuer_url": "https://identity.example/", "audience": "umbod-api"},
    )
    runtime = grant_runtime
    if getattr(request, "param", "verified") == "local":
        config = AppConfig(
            runtime={"profile": "local", "auth": "dev"},
            rest={"metrics_enabled": False},
            connector_store={"type": "inmemory"},
            admin_authentication={"mode": "simulation", "simulated_admin": True},
        )
        factories = ConnectorApiDependencyFactories.from_settings(
            config, runtime
        )
        app = create_app_with_dependency_factories(factories)
    else:
        factories = ConnectorApiDependencyFactories.from_settings(
            config, runtime
        )
        app = create_app_with_dependency_factories(
            factories, admin_verifier=TestDeploymentVerifier()
        )
    with TestClient(app) as client:
        yield client


@pytest.fixture
def group_headers(grant_client: TestClient, grant_runtime: PersistenceRuntime) -> dict[str, str]:
    assert grant_client.portal is not None
    group = grant_client.portal.call(register_group_instance, grant_runtime.database, _GROUP["group_id"])
    return {**_ADMIN, "Group-Instance": group.instance_id}


@pytest.fixture
def other_group_id(grant_client: TestClient, grant_runtime: PersistenceRuntime) -> str:
    assert grant_client.portal is not None
    group = grant_client.portal.call(register_group_instance, grant_runtime.database, "other")
    return group.group_id


@pytest.fixture
def discovered_connector(grant_client: TestClient, grant_runtime: PersistenceRuntime) -> str:
    discover_shared_tools(grant_client, grant_runtime)
    return "test"


@pytest.fixture
def provisioned_connector(grant_client: TestClient, discovered_connector: str) -> str:
    assert grant_client.post("/api/admin/connectors/downstream_mcp/test/publish", headers=_ADMIN).is_success
    activation = {"operations": [activate("tool", "echo", "enabled")]}
    assert grant_client.patch(
        "/api/admin/connectors/downstream_mcp/test/capabilities?include=tools", headers=_ADMIN, json=activation
    ).is_success
    return discovered_connector


def _connector_batch(connector_id: str, capability_key: str) -> dict[str, JsonValue]:
    return {
        "operation": "patch_connectors",
        "connectors": [{"connector_id": connector_id, "permission_status": "enabled"}],
        "capabilities": [
            {
                "connector_id": connector_id,
                "capability_kind": "tool",
                "capability_key": capability_key,
                "permission_status": "enabled",
            }
        ],
    }


def test_grant_patch_accepts_group_instance_from_empty_catalogue(
    grant_client: TestClient, group_headers: dict[str, str], provisioned_connector: str,
) -> None:
    catalogue = grant_client.get(_GRANTS, params=_GROUP, headers=_ADMIN)
    assert catalogue.status_code == 200
    assert catalogue.json()["grants"] == []
    instance = catalogue.headers["Group-Instance"]
    assert instance == group_headers["Group-Instance"]

    response = grant_client.patch(
        _GRANTS, params=_GROUP, headers={**_ADMIN, "Group-Instance": instance},
        json=_connector_batch(provisioned_connector, "echo"),
    )
    assert response.status_code == 204, response.text


@pytest.mark.parametrize("grant_client", ["verified", "local"], indirect=True)
@pytest.mark.parametrize("mode", ["batch", "single"])
def test_connector_and_capability_grants_round_trip_through_group_endpoint(
    grant_client: TestClient,
    group_headers: dict[str, str],
    discovered_connector: str,
    mode: Literal["batch", "single"],
) -> None:
    connector = {"kind": "connector", "connector_id": discovered_connector}
    capability = {
        "kind": "connector_capability",
        "connector_id": discovered_connector,
        "capability_kind": "tool",
        "capability_key": "echo",
    }
    assignments = [
        {"resource": connector, "action": "access"},
        {"resource": capability, "action": "use"},
    ]
    commands = (
        [_connector_batch(discovered_connector, "echo")]
        if mode == "batch"
        else [{"operation": "grant", **assignment} for assignment in assignments]
    )

    for command in commands:
        response = grant_client.patch(
            _GRANTS, params=_GROUP, headers=group_headers, json=command
        )
        assert response.status_code == 204, response.text

    assert (
        grant_client.get(_GRANTS, params=_GROUP, headers=_ADMIN).json()["grants"]
        == assignments
    )


_TARGETS = "/api/admin/permissions/assignable-targets"


def _exposure_target(client: TestClient) -> dict[str, JsonValue]:
    response = client.get(_TARGETS, params={"include": "exposure"}, headers=_ADMIN)
    assert response.status_code == 200, response.text
    assert response.json()["capabilities"]
    assert all(isinstance(item["description"], str) for item in response.json()["capabilities"])
    target, = response.json()["connectors"]
    return target


def test_exposure_only_changes_keep_other_groups_and_default_and_inherit_removes_exact_id(
    grant_client: TestClient, group_headers: dict[str, str], provisioned_connector: str,
    other_group_id: str,
) -> None:
    plain, = grant_client.get(_TARGETS, headers=_ADMIN).json()["connectors"]
    assert "direct_only" not in plain and "exposure" not in plain
    policy = {"mode": "code_mode", "groups": {other_group_id: {"mode": "direct"}}}
    seeded = grant_client.patch(
        f"/api/admin/connectors/downstream_mcp/{provisioned_connector}/capabilities?include=exposure",
        headers=_ADMIN,
        json={"operations": [{"operation": "set_tool_exposure", "expected_revision": 0, "policy": policy}]},
    )
    assert seeded.status_code == 200, seeded.text
    for revision, mode, expected in (
        (1, "deferred", {"other": {"mode": "direct"}, _GROUP["group_id"]: {"mode": "deferred"}}),
        (2, "inherit", policy["groups"]),
    ):
        update = {"connector_id": provisioned_connector, "expected_revision": revision, "mode": mode}
        result = grant_client.patch(
            _GRANTS, params=_GROUP, headers=group_headers,
            json={"operation": "patch_connectors", "exposures": [update]},
        )
        assert result.status_code == 204, result.text
        assert _exposure_target(grant_client) == {
            **plain, "direct_only": False,
            "exposure": {"revision": revision + 1, "policy": {"mode": "code_mode", "groups": expected}},
        }


def test_stale_exposure_refuses_connector_and_capability_grants(
    grant_client: TestClient, group_headers: dict[str, str], provisioned_connector: str,
) -> None:
    update = {"connector_id": provisioned_connector, "expected_revision": 1, "mode": "deferred"}
    result = grant_client.patch(
        _GRANTS, params=_GROUP, headers=group_headers,
        json={**_connector_batch(provisioned_connector, "echo"), "exposures": [update]},
    )
    assert result.status_code == 409, result.text
    assert result.json() == {"detail": {"code": "tool_exposure_revision_conflict"}}
    assert grant_client.get(_GRANTS, params=_GROUP, headers=_ADMIN).json()["grants"] == []
    assert _exposure_target(grant_client)["exposure"] == {"revision": 0, "policy": {"mode": "code_mode", "groups": {}}}


def test_managed_uploaded_file_connector_is_direct_only_on_reads_and_writes(
    grant_client: TestClient, group_headers: dict[str, str], grant_runtime: PersistenceRuntime,
) -> None:
    assert grant_client.portal is not None
    provisioned_connector = grant_client.portal.call(
        publish_managed_inventory, grant_runtime.database, True,
    )
    target = _exposure_target(grant_client)
    assert target["direct_only"] is True
    assert target["exposure"] == {"revision": 0, "policy": {"mode": "direct", "groups": {}}}
    update = {"connector_id": provisioned_connector, "expected_revision": 0, "mode": "code_mode"}
    result = grant_client.patch(
        _GRANTS, params=_GROUP, headers=group_headers,
        json={
            "operation": "patch_connectors",
            "capabilities": _connector_batch(provisioned_connector, "greet")["capabilities"],
            "exposures": [update],
        },
    )
    assert result.status_code == 422, result.text
    assert result.json() == {"detail": {"code": "direct_tools_required"}}
    assert grant_client.get(_GRANTS, params=_GROUP, headers=_ADMIN).json()["grants"] == []


@pytest.mark.parametrize(("connector_id", "revision", "count", "status", "code"), [
    ("test", 0, 2, 422, "validation_error"),
    ("test", -1, 1, 422, "validation_error"),
    ("test", True, 1, 422, "validation_error"),
    ("internal:filesystem", 0, 1, 422, "invalid_provider_key"),
    ("bad key", 0, 1, 422, "invalid_provider_key"),
    ("*", 0, 1, 422, "invalid_provider_key"),
    ("unknown", 0, 1, 404, "connector_not_found"),
])
def test_exposure_batch_rejects_invalid_targets_and_revisions(
    grant_client: TestClient, group_headers: dict[str, str], connector_id: str,
    revision: int, count: int, status: int, code: str,
) -> None:
    update = {"connector_id": connector_id, "expected_revision": revision, "mode": "direct"}
    result = grant_client.patch(
        _GRANTS, params=_GROUP, headers=group_headers,
        json={"operation": "patch_connectors", "exposures": [update] * count},
    )
    assert result.status_code == status, result.text
    assert result.json()["detail"]["code"] == code


def test_connector_batch_rejects_all_changes_if_a_target_is_unknown(
    grant_client: TestClient,
    group_headers: dict[str, str],
    discovered_connector: str,
) -> None:
    response = grant_client.patch(
        _GRANTS,
        params=_GROUP,
        headers=group_headers,
        json=_connector_batch(discovered_connector, "not-a-real-capability"),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "connector_capability_not_found"}}
    assert (
        grant_client.get(_GRANTS, params=_GROUP, headers=_ADMIN).json()["grants"] == []
    )


def test_connector_patch_refuses_the_replaced_group_instance(
    grant_client: TestClient,
    group_headers: dict[str, str],
    discovered_connector: str,
) -> None:
    GroupDeletionHttp(grant_client, _GROUP["group_id"], _ADMIN).complete()
    assert grant_client.post(_GROUPS, json=_GROUP, headers=_ADMIN).status_code == 204

    response = grant_client.patch(
        _GRANTS,
        params=_GROUP,
        headers=group_headers,
        json=_connector_batch(discovered_connector, "echo"),
    )

    assert response.status_code == 409
    assert response.json() == {"detail": {"code": "group_instance_changed"}}
    assert (
        grant_client.get(_GRANTS, params=_GROUP, headers=_ADMIN).json()["grants"] == []
    )


def test_group_patch_changes_one_shared_namespace_bundle_without_overwriting_other_groups(
    grant_client: TestClient,
    group_headers: dict[str, str],
    other_group_id: str,
) -> None:
    other = {"group_id": other_group_id, "access": "read"}
    created = grant_client.post(
        _NAMESPACES, headers=_ADMIN, json={"name": "Shared", "groups": [other]}
    )
    assert created.status_code == 201, created.text
    namespace = created.json()
    command = {
        "operation": "set_namespace_access",
        "resource": {"kind": "filesystem_namespace", "namespace_id": namespace["id"]},
        "expected_revision": namespace["revision"],
        "access": "read_write",
    }

    updated = grant_client.patch(
        _GRANTS, params=_GROUP, headers=group_headers, json=command
    )
    stale = grant_client.patch(
        _GRANTS,
        params=_GROUP,
        headers=group_headers,
        json={**command, "access": "none"},
    )

    assert updated.status_code == 204, updated.text
    assert stale.status_code == 409
    assert stale.json() == {"detail": {"code": "filesystem_policy_stale"}}
    (current,) = grant_client.get(_NAMESPACES, headers=_ADMIN).json()["namespaces"]
    assert {row["group_id"]: row["access"] for row in current["groups"]} == {
        "other": "read",
        _GROUP["group_id"]: "read_write",
    }
    assert current["root_revision"] == namespace["root_revision"]
    assert current["revision"] == namespace["revision"] + 1
    assert (
        grant_client.patch(
            _GRANTS,
            params=_GROUP,
            headers=group_headers,
            json={
                **command,
                "expected_revision": current["revision"],
                "access": "none",
            },
        ).status_code
        == 204
    )
    assert (
        grant_client.get(_GRANTS, params=_GROUP, headers=_ADMIN).json()["grants"] == []
    )


@pytest.mark.parametrize("grant_client", ["local"], indirect=True)
def test_simulated_admin_cannot_change_shared_namespace_access(
    grant_client: TestClient,
    group_headers: dict[str, str],
) -> None:
    response = grant_client.patch(
        _GRANTS,
        params=_GROUP,
        headers=group_headers,
        json={
            "operation": "set_namespace_access",
            "resource": {"kind": "filesystem_namespace", "namespace_id": str(uuid4())},
            "expected_revision": 1,
            "access": "read",
        },
    )

    assert response.status_code == 401


def test_admin_group_patch_does_not_allow_direct_node_acl_mutations(
    grant_client: TestClient,
    group_headers: dict[str, str],
) -> None:
    response = grant_client.patch(
        _GRANTS,
        params=_GROUP,
        headers=group_headers,
        json={
            "operation": "grant",
            "resource": {"kind": "filesystem_node", "node_id": str(uuid4())},
            "action": "read",
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "validation_error"
