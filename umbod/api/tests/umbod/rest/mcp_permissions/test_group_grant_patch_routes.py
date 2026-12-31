from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue

from tests.support.capability_operations import activate
from tests.support.connector_grant_http import group_instance_id, patch_connector_grants
from tests.support.explicit_group_grants import register_group_instance
from tests.umbod.rest.groups.deletion_review_http import GroupDeletionHttp
from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp, discover_shared_tools
from tests.umbod.rest.user_catalogue.managed_inventory import publish_managed_inventory
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.groups.target import GROUP_IDENTITY
from umbod.core.persistence import PersistenceRuntime
from umbod.rest.mcp_permissions.dependencies import get_target_registry


_BASE = "/api/admin/permissions/targets/group"
_GROUPS = "/api/admin/groups"
_NAMESPACES = "/api/admin/filesystem/namespaces"
_ADMIN = {"Authorization": "Bearer test-grant-administrator"}
_GROUP = {"group_id": " Ops/Team +% "}


@pytest.fixture
def group_path(grant_client: TestClient, grant_runtime: PersistenceRuntime) -> str:
    assert grant_client.portal is not None
    group = grant_client.portal.call(register_group_instance, grant_runtime.database, _GROUP["group_id"])
    return f"{_BASE}/{group.instance_id}"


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


@pytest.mark.parametrize("grant_client", ["verified", "local"], indirect=True)
def test_connector_batch_commits_whole_exact_and_exposure_changes_together(
    grant_client: TestClient, group_path: str, provisioned_connector: str,
) -> None:
    path = f"{group_path}/connector-grants"
    catalogue = grant_client.get(path, headers=_ADMIN)
    assert catalogue.status_code == 200
    assert catalogue.json()["connectors"] == catalogue.json()["direct"] == []
    exact = {"connector_id": provisioned_connector, "capability_kind": "tool", "capability_key": "echo"}
    for kind, action, resource in (
        ("connector", "access", {"connector_id": provisioned_connector}),
        ("connector_capability", "use", exact),
    ):
        singleton = {"operation": "grant", "resource": {"kind": kind, **resource}, "action": action}
        rejected = grant_client.patch(path, headers=_ADMIN, json=singleton)
        assert rejected.status_code == 422
        assert rejected.json() == {"detail": "Invalid permission grant"}
    assert grant_client.get(path, headers=_ADMIN).json() == catalogue.json()

    update = {"connector_id": provisioned_connector, "expected_revision": 0, "mode": "deferred"}
    response = grant_client.patch(
        path, headers=_ADMIN,
        json={**_connector_batch(provisioned_connector, "echo"), "exposures": [update]},
    )
    assert response.status_code == 204, response.text
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert grant_client.get(path, headers=_ADMIN).json() == {
        **catalogue.json(), "connectors": [provisioned_connector], "direct": [exact],
    }
    exposure = grant_client.get(f"{group_path}/tool-exposure", headers=_ADMIN).json()
    assert exposure["overrides"] == [{"provider_key": f"connector:{provisioned_connector}", "mode": "deferred"}]


_TARGETS = "/api/admin/permissions/assignable-targets"


def _exposure_target(client: TestClient) -> dict[str, JsonValue]:
    response = client.get(_TARGETS, headers=_ADMIN)
    assert response.status_code == 200, response.text
    assert response.json()["capabilities"]
    assert all(isinstance(item["description"], str) for item in response.json()["capabilities"])
    target, = response.json()["connectors"]
    return target


def test_exposure_only_changes_keep_other_groups_and_default_and_inherit_removes_exact_id(
    grant_client: TestClient, group_path: str, provisioned_connector: str,
    other_group_id: str,
) -> None:
    initial = _exposure_target(grant_client)
    assert initial["direct_only"] is False
    assert initial["exposure"] == {"revision": 0, "default_mode": "code_mode"}
    other_instance = group_instance_id(grant_client, other_group_id, headers=_ADMIN)
    patch_connector_grants(grant_client, other_group_id, {
        "exposures": [{"connector_id": provisioned_connector, "expected_revision": 0, "mode": "direct"}],
    }, headers=_ADMIN)
    assert _exposure_target(grant_client)["exposure"] == {"revision": 1, "default_mode": "code_mode"}
    for revision, mode in ((1, "deferred"), (2, "inherit")):
        update = {"connector_id": provisioned_connector, "expected_revision": revision, "mode": mode}
        result = grant_client.patch(
            f"{group_path}/connector-grants", headers=_ADMIN,
            json={"operation": "patch_connectors", "exposures": [update]},
        )
        assert result.status_code == 204, result.text
        selected = grant_client.get(f"{group_path}/tool-exposure", headers=_ADMIN).json()
        assert selected["overrides"] == ([] if mode == "inherit" else [{
            "provider_key": f"connector:{provisioned_connector}", "mode": mode,
        }])
        assert _exposure_target(grant_client) == {
            **initial, "exposure": {"revision": revision + 1, "default_mode": "code_mode"},
        }
        other = grant_client.get(f"{_BASE}/{other_instance}/tool-exposure", headers=_ADMIN).json()
        assert other["overrides"] == [{"provider_key": f"connector:{provisioned_connector}", "mode": "direct"}]


def test_connector_policy_cannot_bypass_missing_exposure_domain(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, admin, factories, _ = admin_permission_http
    assert client.portal is not None
    runtime = factories.persistence_runtime
    discover_shared_tools(client, runtime)
    group = client.portal.call(register_group_instance, runtime.database, "connectors only")
    path = f"{_BASE}/{group.instance_id}"
    target = GROUP_IDENTITY.target
    limited = replace(target, policy=replace(target.policy, domains=frozenset({"connectors"})))
    admin.dependency_overrides[get_target_registry] = lambda: GrantTargetRegistry((limited,))
    grants = f"{path}/connector-grants"
    before = client.get(grants).raise_for_status().json()
    command = _connector_batch("test", "echo")
    exposure = {"connector_id": "test", "mode": "deferred", "expected_revision": 0}
    for response in (
        client.get(f"{path}/tool-exposure"),
        client.patch(grants, json={**command, "exposures": [exposure]}),
    ):
        assert response.status_code == 404
        assert response.json() == {"detail": "Permission target not found"}
    assert client.get(grants).json() == before
    assert client.patch(grants, json=command).status_code == 204


def test_stale_exposure_refuses_connector_and_capability_grants(
    grant_client: TestClient, group_path: str, provisioned_connector: str,
) -> None:
    update = {"connector_id": provisioned_connector, "expected_revision": 1, "mode": "deferred"}
    result = grant_client.patch(
        f"{group_path}/connector-grants", headers=_ADMIN,
        json={**_connector_batch(provisioned_connector, "echo"), "exposures": [update]},
    )
    assert result.status_code == 409, result.text
    assert result.json() == {"detail": {"code": "tool_exposure_revision_conflict"}}
    snapshot = grant_client.get(f"{group_path}/connector-grants", headers=_ADMIN).json()
    assert snapshot["connectors"] == snapshot["direct"] == []
    assert _exposure_target(grant_client)["exposure"] == {"revision": 0, "default_mode": "code_mode"}


def test_managed_uploaded_file_connector_is_direct_only_on_reads_and_writes(
    grant_client: TestClient, group_path: str, grant_runtime: PersistenceRuntime,
) -> None:
    assert grant_client.portal is not None
    provisioned_connector = grant_client.portal.call(
        publish_managed_inventory, grant_runtime.database, True,
    )
    target = _exposure_target(grant_client)
    assert target["direct_only"] is True
    assert target["exposure"] == {"revision": 0, "default_mode": "direct"}
    update = {"connector_id": provisioned_connector, "expected_revision": 0, "mode": "code_mode"}
    result = grant_client.patch(
        f"{group_path}/connector-grants", headers=_ADMIN,
        json={
            "operation": "patch_connectors",
            "capabilities": _connector_batch(provisioned_connector, "greet")["capabilities"],
            "exposures": [update],
        },
    )
    assert result.status_code == 422, result.text
    assert result.json() == {"detail": {"code": "direct_tools_required"}}
    snapshot = grant_client.get(f"{group_path}/connector-grants", headers=_ADMIN).json()
    assert snapshot["connectors"] == snapshot["direct"] == []


def test_invalid_exposure_rolls_back_the_whole_connector_batch(
    grant_client: TestClient, group_path: str, provisioned_connector: str,
) -> None:
    path = f"{group_path}/connector-grants"
    before = grant_client.get(path, headers=_ADMIN).raise_for_status().json()
    exposure = _exposure_target(grant_client)["exposure"]
    batch = _connector_batch(provisioned_connector, "echo")
    for connector_id, revision, count, status, detail in (
        (provisioned_connector, 0, 2, 422, "Invalid permission grant"),
        (provisioned_connector, -1, 1, 422, "Invalid permission grant"),
        (provisioned_connector, True, 1, 422, "Invalid permission grant"),
        ("internal:filesystem", 0, 1, 422, {"code": "invalid_provider_key"}),
        ("bad key", 0, 1, 422, {"code": "invalid_provider_key"}),
        ("*", 0, 1, 422, {"code": "invalid_provider_key"}),
        ("unknown", 0, 1, 404, {"code": "connector_not_found"}),
    ):
        update = {"connector_id": connector_id, "expected_revision": revision, "mode": "direct"}
        result = grant_client.patch(path, headers=_ADMIN, json={**batch, "exposures": [update] * count})
        assert result.status_code == status, result.text
        assert result.json() == {"detail": detail}
        assert grant_client.get(path, headers=_ADMIN).json() == before
        assert _exposure_target(grant_client)["exposure"] == exposure


def test_connector_batch_rejects_all_changes_if_a_target_is_unknown(
    grant_client: TestClient,
    group_path: str,
    discovered_connector: str,
) -> None:
    response = grant_client.patch(
        f"{group_path}/connector-grants", headers=_ADMIN,
        json=_connector_batch(discovered_connector, "not-a-real-capability"),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "connector_capability_not_found"}}
    snapshot = grant_client.get(f"{group_path}/connector-grants", headers=_ADMIN).json()
    assert snapshot["connectors"] == snapshot["direct"] == []


def test_recreated_group_refuses_the_old_instance_in_every_domain(
    grant_client: TestClient, group_path: str, group_commands: dict[str, dict[str, JsonValue]],
) -> None:
    GroupDeletionHttp(grant_client, _GROUP["group_id"], _ADMIN).complete()
    assert grant_client.post(_GROUPS, json=_GROUP, headers=_ADMIN).status_code == 204
    replacement = group_instance_id(grant_client, _GROUP["group_id"], headers=_ADMIN)
    assert f"{_BASE}/{replacement}" != group_path
    for domain, command in group_commands.items():
        path = f"{group_path}/{domain}"
        current = f"{_BASE}/{replacement}/{domain}"
        before = grant_client.get(current, headers=_ADMIN).raise_for_status().json()
        headers = {**_ADMIN, "Group-Instance": replacement}
        missing = grant_client.get(path, headers=headers, params=_GROUP)
        assert missing.status_code == 404
        assert missing.json() == {"detail": "Permission target not found"}
        assert missing.headers["cache-control"] == "no-store"
        response = grant_client.patch(path, params=_GROUP, headers=headers, json=command)
        assert response.status_code == 409
        assert response.json() == {"detail": {"code": "group_instance_changed"}}
        assert response.headers["cache-control"] == "no-store"
        assert grant_client.get(current, headers=_ADMIN).json() == before


def test_group_patch_changes_one_shared_namespace_bundle_without_overwriting_other_groups(
    grant_client: TestClient,
    group_path: str,
    other_group_id: str,
) -> None:
    other = {"group_id": other_group_id, "access": "read"}
    created = grant_client.post(
        _NAMESPACES, headers=_ADMIN, json={"name": "Shared"}
    )
    assert created.status_code == 201, created.text
    assert created.json()["groups"] == []
    other_instance = group_instance_id(grant_client, other_group_id, headers=_ADMIN)
    assigned = grant_client.patch(f"{_BASE}/{other_instance}/filesystem-grants", headers=_ADMIN, json={
        "operation": "set_namespace_access",
        "resource": {"kind": "filesystem_namespace", "namespace_id": created.json()["id"]},
        "expected_revision": created.json()["revision"], "access": "read",
    })
    assert assigned.status_code == 204
    namespace, = grant_client.get(_NAMESPACES, headers=_ADMIN).json()["namespaces"]
    assert namespace["groups"] == [other]
    command = {
        "operation": "set_namespace_access",
        "resource": {"kind": "filesystem_namespace", "namespace_id": namespace["id"]},
        "expected_revision": namespace["revision"],
        "access": "read_write",
    }

    updated = grant_client.patch(
        f"{group_path}/filesystem-grants", headers=_ADMIN, json=command
    )
    stale = grant_client.patch(
        f"{group_path}/filesystem-grants", headers=_ADMIN,
        json={**command, "access": "none"},
    )

    assert updated.status_code == 204, updated.text
    assert updated.content == b""
    assert updated.headers["cache-control"] == "no-store"
    after = grant_client.get(f"{group_path}/filesystem-grants", headers=_ADMIN).json()
    assert after["can_edit"] is True
    assert after["namespaces"] == [{
        "name": "Shared", "description": "", "namespace_id": namespace["id"],
        "root_node_id": namespace["root_node_id"], "direct": "read_write", "revision": namespace["revision"] + 1,
    }]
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
            f"{group_path}/filesystem-grants", headers=_ADMIN,
            json={
                **command,
                "expected_revision": current["revision"],
                "access": "none",
            },
        ).status_code
        == 204
    )
    snapshot = grant_client.get(f"{group_path}/filesystem-grants", headers=_ADMIN).json()
    assert snapshot == {
        **after, "namespaces": [{**after["namespaces"][0], "direct": "none", "revision": current["revision"] + 1}],
    }
    remaining, = grant_client.get(_NAMESPACES, headers=_ADMIN).json()["namespaces"]
    assert remaining["groups"] == [other]


@pytest.mark.parametrize("grant_client", ["local"], indirect=True)
def test_simulated_admin_cannot_change_namespace_access_or_builtin_exposure(
    grant_client: TestClient,
    group_path: str,
) -> None:
    response = grant_client.patch(
        f"{group_path}/filesystem-grants", headers=_ADMIN,
        json={
            "operation": "set_namespace_access",
            "resource": {"kind": "filesystem_namespace", "namespace_id": str(uuid4())},
            "expected_revision": 1,
            "access": "read",
        },
    )

    assert response.status_code == 401
    assert grant_client.get(f"{group_path}/filesystem-grants", headers=_ADMIN).json()["can_edit"] is False
    exposure = f"{group_path}/tool-exposure"
    before = grant_client.get(exposure, headers=_ADMIN).json()
    assert before["providers"] == []
    denied = grant_client.patch(exposure, headers=_ADMIN, json={
        "provider_key": "internal:filesystem", "expected_revision": 0, "mode": "deferred",
    })
    assert denied.status_code == 401
    assert denied.json() == {"detail": "Unauthorized"}
    assert grant_client.get(exposure, headers=_ADMIN).json() == before


def test_admin_group_patch_does_not_allow_direct_node_acl_mutations(
    grant_client: TestClient,
    group_path: str,
) -> None:
    response = grant_client.patch(
        f"{group_path}/filesystem-grants", headers=_ADMIN,
        json={
            "operation": "grant",
            "resource": {"kind": "filesystem_node", "node_id": str(uuid4())},
            "action": "read",
        },
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid permission grant"}
