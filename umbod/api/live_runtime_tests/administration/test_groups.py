from uuid import uuid4

import httpx2
import pytest

from tests.support.connector_grant_http import patch_connector_grants
from live_runtime_tests.support.endpoints import RuntimeEndpoints

pytestmark = pytest.mark.live_development


def registered_group(group_id: str) -> dict[str, object]:
    return {"group_id": group_id, "label": group_id, "description": "", "revision": 1}


@pytest.mark.parametrize("group_id", [".", ".."])
def test_shared_group_dot_segment_ids_use_body_and_query_operations(
    runtime_endpoints: RuntimeEndpoints, group_id: str,
) -> None:
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, timeout=30) as client:
        registered = client.post("/api/admin/groups", json={"group_id": group_id})
        assert registered.status_code == 204, registered.text
        try:
            permissions = client.get(
                "/api/admin/permissions/group-grants", params={"group_id": group_id},
            )
            assert permissions.status_code == 200, permissions.text
            assert permissions.json() == {"group_id": group_id, "resource_kind": "all", "grants": []}
            patch_connector_grants(client, group_id, {"connectors": [{"connector_id": "unused", "permission_status": "disabled"}]})
        finally:
            removed = client.request("DELETE", "/api/admin/groups", json={"group_id": group_id})
            assert removed.status_code == 204, removed.text


def test_shared_catalogue_preserves_exact_group_ids_with_slashes(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = " shared/" + uuid4().hex + " "
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, timeout=30) as client:
        registered = client.post("/api/admin/groups", json={"group_id": group_id})
        assert registered.status_code == 204, registered.text
        try:
            catalogue = client.get("/api/admin/groups")
            assert catalogue.status_code == 200, catalogue.text
            assert registered_group(group_id) in catalogue.json()["groups"]
            assert group_id.strip() not in [group["group_id"] for group in catalogue.json()["groups"]]
        finally:
            removed = client.request("DELETE", "/api/admin/groups", json={"group_id": group_id})
            assert removed.status_code == 204, removed.text


def test_shared_group_registration_rejects_untrusted_cookie_mutation(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = "shared-csrf-" + uuid4().hex
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, timeout=30) as client:
        rejected = client.post("/api/admin/groups", json={"group_id": group_id}, headers={
            "Cookie": "web-session=runtime-test", "Origin": "https://untrusted.invalid",
        })
        assert rejected.status_code == 403, rejected.text
        catalogue = client.get("/api/admin/groups")
        assert catalogue.status_code == 200, catalogue.text
        assert group_id not in [group["group_id"] for group in catalogue.json()["groups"]]


def test_shared_group_registration_and_independent_connector_usage(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = "shared-connector-" + uuid4().hex
    groups_path = "/api/admin/groups"
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, timeout=30) as client:
        original_policy = client.get("/api/admin/filesystem/namespaces")
        assert original_policy.status_code == 200, original_policy.text
        target_path = "/api/admin/permissions/assignable-targets?include=exposure"
        targets = client.get(target_path)
        assert targets.status_code == 200, targets.text
        connectors = targets.json()["connectors"]
        assert connectors
        assert all(isinstance(connector["icon_url"], str) for connector in connectors)
        connector = next(item for item in connectors if not item["direct_only"])
        connector_id = connector["connector_id"]
        revision = connector["exposure"]["revision"]
        registered = client.post(groups_path, json={"group_id": group_id})
        assert registered.status_code == 204, registered.text
        try:
            catalogue = client.get(groups_path)
            assert catalogue.status_code == 200, catalogue.text
            assert registered_group(group_id) in catalogue.json()["groups"]
            patch_connector_grants(client, group_id, {
                "connectors": [{"connector_id": connector_id, "permission_status": "enabled"}],
                "exposures": [{"connector_id": connector_id, "expected_revision": revision, "mode": "deferred"}],
            })
            updated = client.get(target_path).raise_for_status().json()["connectors"]
            saved = next(item["exposure"] for item in updated if item["connector_id"] == connector_id)
            assert saved["policy"]["mode"] == "direct"
            assert saved["policy"]["groups"][group_id] == {"mode": "deferred"}
            assert saved["revision"] == revision + 1
            blocked = client.request("DELETE", groups_path, json={"group_id": group_id})
            assert blocked.status_code == 409, blocked.text
            policy = client.get("/api/admin/filesystem/namespaces")
            assert policy.status_code == 200, policy.text
            assert policy.json() == original_policy.json()
        finally:
            current = client.get(target_path).raise_for_status().json()["connectors"]
            latest = next(item["exposure"] for item in current if item["connector_id"] == connector_id)
            patch_connector_grants(client, group_id, {
                "exposures": [{"connector_id": connector_id, "expected_revision": latest["revision"], "mode": "inherit"}],
                "connectors": [{"connector_id": connector_id, "permission_status": "disabled"}],
            })
            removed = client.request("DELETE", groups_path, json={"group_id": group_id})
            assert removed.status_code == 204, removed.text


def test_shared_group_registration_and_independent_filesystem_usage(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = "shared-group-" + uuid4().hex
    groups_path = "/api/admin/groups"
    namespace_path = "/api/admin/filesystem/namespaces"
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, timeout=30) as client:
        registered = client.post(groups_path, json={"group_id": group_id})
        assert registered.status_code == 204, registered.text
        namespace: dict[str, object] | None = None
        try:
            assert client.post(groups_path, json={"group_id": group_id}).status_code == 204
            assert client.get(groups_path).json()["groups"].count(registered_group(group_id)) == 1
            grants_path = "/api/admin/permissions/group-grants"
            connector_query = {"group_id": group_id, "resource_kind": "connector"}
            capability_query = {"group_id": group_id, "resource_kind": "connector_capability"}
            for query in (connector_query, capability_query):
                assignments = client.get(grants_path, params=query)
                assert assignments.status_code == 200
                assert assignments.json() == {**query, "grants": []}
            created = client.post(namespace_path, json={
                "name": "group-lifecycle-" + uuid4().hex, "groups": [{"group_id": group_id, "access": "read_write"}],
            })
            assert created.status_code == 201, created.text
            namespace = created.json()
            assert client.request("DELETE", groups_path, json={"group_id": group_id}).status_code == 409
            reduced = client.put(namespace_path + "/" + str(namespace["id"]), json={
                "name": namespace["name"], "expected_revision": namespace["revision"],
                "groups": [{"group_id": group_id, "access": "read"}],
            })
            assert reduced.status_code == 200, reduced.text
            namespace = reduced.json()
            assert client.request("DELETE", groups_path, json={"group_id": group_id}).status_code == 409
            for query in (connector_query, capability_query):
                assignments = client.get(grants_path, params=query)
                assert assignments.status_code == 200
                assert assignments.json() == {**query, "grants": []}
        finally:
            if namespace is not None:
                current = next(item for item in client.get(namespace_path).json()["namespaces"] if item["id"] == namespace["id"])
                cleared = client.put(namespace_path + "/" + str(namespace["id"]), json={
                    "name": current["name"], "expected_revision": current["revision"], "groups": [],
                })
                assert cleared.status_code == 200, cleared.text
            removed = client.request("DELETE", groups_path, json={"group_id": group_id})
            assert removed.status_code == 204, removed.text
        assert group_id not in [group["group_id"] for group in client.get(groups_path).json()["groups"]]
