import os
from uuid import uuid4

import httpx2
import pytest

from live_runtime_tests.support.deletion import delete_group, delete_namespace, workspace_client
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.group_target import GroupTarget

pytestmark = pytest.mark.live_unmapped_identity


@pytest.mark.asyncio
async def test_running_skill_source_discovery_requires_an_administrator(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    endpoint = runtime_endpoints.api_base_url + "/api/admin/skill-source-types"
    member = {"Authorization": f"Bearer {os.environ['UMBOD_TEST_MEMBER_BEARER_TOKEN']}"}
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    async with httpx2.AsyncClient(timeout=10) as api:
        discovery = await api.get(endpoint, headers=admin)
        assert discovery.status_code == 200
        assert discovery.headers["Cache-Control"] == "no-store"
        github = next(item for item in discovery.json()["items"] if item["type"] == "github")
        assert "validate" in github["supported_operations"]
        assert "access" in github["configuration_schema"]["required"]
        assert (await api.get(endpoint)).status_code == 401
        assert (await api.get(endpoint, headers=member)).status_code == 403


@pytest.mark.asyncio
async def test_running_skill_sources_reject_an_unconfigured_github_app_connection(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    path = "/api/admin/skill-sources"
    name = f"Kind skills {uuid4()}"
    command = {
        "name": name,
        "type": "github",
        "config": {
            "repository_url": "https://github.com/umbod-kind-fixture/nonexistent-skills",
            "ref": "main",
            "directory": "skills",
            "access": {"type": "github_app", "connection_id": "unresolved-fixture"},
        },
    }
    secondary_api = os.environ["UMBOD_TEST_API_B_BASE_URL"]
    member = {"Authorization": f"Bearer {os.environ['UMBOD_TEST_MEMBER_BEARER_TOKEN']}"}
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    async with httpx2.AsyncClient(timeout=10) as api:
        endpoint = runtime_endpoints.api_base_url + path
        for url in (f"{endpoint}/validate", endpoint):
            assert (await api.post(url, json=command)).status_code == 401
            assert (
                await api.post(url, json=command, headers=member)
            ).status_code == 403
            rejection = await api.post(url, json=command, headers=admin)
            assert rejection.status_code == 422
            assert rejection.json() == {"detail": {"code": "connection_not_configured"}}

        saved = await api.get(secondary_api + path, headers=admin)

    assert saved.status_code == 200
    assert all(item["name"] != name for item in saved.json()["items"])


@pytest.mark.asyncio
async def test_running_github_app_connection_routes_require_an_administrator(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    endpoint = (
        runtime_endpoints.api_base_url
        + "/api/admin/skill-source-github-app-connections"
    )
    member = {"Authorization": f"Bearer {os.environ['UMBOD_TEST_MEMBER_BEARER_TOKEN']}"}
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    probe = "invalid-github-app-secret-probe"
    command = {
        "name": "Private skills",
        "repository_url": "https://github.com/acme/private-skills",
        "repository_id": 101,
        "app_id": 202,
        "installation_id": 303,
        "private_key": probe,
    }

    async with httpx2.AsyncClient(timeout=10) as api:
        assert (await api.get(endpoint)).status_code == 401
        assert (await api.get(endpoint, headers=member)).status_code == 403
        assert (
            await api.post(endpoint, headers=member, json=command)
        ).status_code == 403
        denied = await api.post(endpoint, headers=admin, json=command)
        assert denied.status_code == 422
        assert probe not in denied.text
        listed = await api.get(endpoint, headers=admin)

    assert listed.status_code == 200
    assert listed.headers["Cache-Control"] == "no-store"
    assert listed.json() == {"items": []}


@pytest.mark.asyncio
async def test_running_skill_grant_target_can_be_used_by_admin_across_workers(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = f" Kind/skill-grants/{uuid4().hex} "
    group = {"group_id": group_id}
    groups = "/api/admin/groups"
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    member = {"Authorization": f"Bearer {os.environ['UMBOD_TEST_MEMBER_BEARER_TOKEN']}"}
    secondary = os.environ["UMBOD_TEST_API_B_BASE_URL"]
    command = {
        "operation": "revoke",
        "resource": {"kind": "skill", "source_id": str(uuid4()), "name": "unpublished"},
        "action": "use",
    }
    async with httpx2.AsyncClient(
        base_url=runtime_endpoints.api_base_url, timeout=10
    ) as api:
        registered = await api.post(groups, json=group, headers=admin)
        assert registered.status_code == 204
        try:
            target = GroupTarget.select(await api.get(groups, headers=admin), group_id)
            grants = target.path("skill-grants")
            visible = await api.get(secondary + grants, headers=admin)
            assert visible.status_code == 200
            assert visible.headers["Cache-Control"] == "no-store"
            assert visible.json() == {**target.identity, "can_edit": True, "items": []}
            for headers, status in (({}, 401), (member, 403)):
                rejected = await api.get(secondary + grants, headers=headers)
                assert rejected.status_code == status
                assert rejected.headers["Cache-Control"] == "no-store"
                assert target.instance_id not in rejected.text

            applied = await api.patch(grants, json=command, headers=admin)
            assert applied.status_code == 204 and not applied.content
            assert applied.headers["Cache-Control"] == "no-store"
            denied = await api.patch(grants, json=command, headers=member)
            assert denied.status_code == 403
            assert denied.headers["Cache-Control"] == "no-store"
        finally:
            with workspace_client(runtime_endpoints) as workspace:
                delete_group(workspace, group_id)

        stale = await api.patch(secondary + grants, json=command, headers=admin)
        assert stale.status_code == 409
        assert stale.json() == {"detail": {"code": "group_instance_changed"}}


@pytest.mark.asyncio
async def test_running_group_patch_updates_shared_namespace_through_another_worker(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = f"Kind namespace group {uuid4().hex}"
    namespace_name = f"Kind shared namespace {uuid4().hex}"
    group = {"group_id": group_id}
    groups = "/api/admin/groups"
    namespaces = "/api/admin/filesystem/namespaces"
    secondary = os.environ["UMBOD_TEST_API_B_BASE_URL"]
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    async with httpx2.AsyncClient(
        base_url=runtime_endpoints.api_base_url, headers=admin, timeout=10
    ) as api:
        assert (await api.post(groups, json=group)).status_code == 204
        try:
            created = await api.post(
                namespaces, json={"name": namespace_name}
            )
            assert created.status_code == 201
            namespace = created.json()
            try:
                target = GroupTarget.select(await api.get(groups), group_id)
                grants = target.path("filesystem-grants")

                async def namespace_access(path: str, expected: str) -> int:
                    snapshot = (await api.get(path)).raise_for_status().json()
                    assert target.identity.items() <= snapshot.items()
                    assert snapshot["can_edit"] and snapshot["nodes"] == []
                    row, = (item for item in snapshot["namespaces"] if item["namespace_id"] == namespace["id"])
                    assert row["direct"] == expected
                    return row["revision"]

                revision = await namespace_access(secondary + grants, "none")
                assert revision == namespace["revision"]
                access = {
                    "operation": "set_namespace_access",
                    "resource": {
                        "kind": "filesystem_namespace",
                        "namespace_id": namespace["id"],
                    },
                    "access": "read_write",
                    "expected_revision": revision,
                }
                changed = await api.patch(grants, json=access)
                assert changed.status_code == 204 and not changed.content
                saved = await namespace_access(secondary + grants, "read_write")
                assert saved == revision + 1
                cleared = await api.patch(secondary + grants, json={
                    **access, "access": "none", "expected_revision": saved,
                })
                assert cleared.status_code == 204 and not cleared.content
                assert await namespace_access(grants, "none") == saved + 1
            finally:
                with workspace_client(runtime_endpoints) as workspace:
                    delete_namespace(workspace, namespace["id"])
        finally:
            with workspace_client(runtime_endpoints) as workspace:
                delete_group(workspace, group_id)
