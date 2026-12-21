import os
from uuid import uuid4

import httpx2
import pytest

from live_runtime_tests.support.deletion import delete_group, workspace_client
from live_runtime_tests.support.endpoints import RuntimeEndpoints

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
async def test_running_skill_grant_token_can_be_used_by_admin_across_workers(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = f" Kind/skill-grants/{uuid4().hex} "
    group = {"group_id": group_id}
    groups = "/api/admin/groups"
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    member = {"Authorization": f"Bearer {os.environ['UMBOD_TEST_MEMBER_BEARER_TOKEN']}"}
    secondary = os.environ["UMBOD_TEST_API_B_BASE_URL"]
    catalogue = secondary + "/api/admin/permissions/skill-grants"
    grants = "/api/admin/permissions/group-grants"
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
            visible = await api.get(catalogue, params=group, headers=admin)
            assert visible.status_code == 200
            assert visible.headers["Cache-Control"] == "no-store"
            assert visible.json() == {"group_id": group_id, "items": []}
            instance = {"Group-Instance": visible.headers["Group-Instance"]}
            assert (await api.get(catalogue, params=group)).status_code == 401
            assert (
                await api.get(catalogue, params=group, headers=member)
            ).status_code == 403

            applied = await api.patch(
                grants, params=group, json=command, headers={**admin, **instance}
            )
            assert applied.status_code == 204
            assert applied.headers["Cache-Control"] == "no-store"
            denied = await api.patch(
                grants, params=group, json=command, headers={**member, **instance}
            )
            assert denied.status_code == 403
            assert denied.headers["Cache-Control"] == "no-store"
        finally:
            with workspace_client(runtime_endpoints) as workspace:
                delete_group(workspace, group_id)

        stale = await api.patch(
            secondary + grants,
            params=group,
            json=command,
            headers={**admin, **instance},
        )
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
    grants = "/api/admin/permissions/group-grants"
    secondary = os.environ["UMBOD_TEST_API_B_BASE_URL"]
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    async with httpx2.AsyncClient(
        base_url=runtime_endpoints.api_base_url, headers=admin, timeout=10
    ) as api:
        assert (await api.post(groups, json=group)).status_code == 204
        try:
            created = await api.post(
                namespaces, json={"name": namespace_name, "groups": []}
            )
            assert created.status_code == 201
            namespace = created.json()
            try:
                catalogue = await api.get(secondary + grants, params=group)
                assert catalogue.status_code == 200
                assert catalogue.json()["grants"] == []
                instance = {"Group-Instance": catalogue.headers["Group-Instance"]}
                access = {
                    "operation": "set_namespace_access",
                    "resource": {
                        "kind": "filesystem_namespace",
                        "namespace_id": namespace["id"],
                    },
                    "access": "read_write",
                    "expected_revision": namespace["revision"],
                }
                changed = await api.patch(
                    grants, params=group, json=access, headers=instance
                )
                assert changed.status_code == 204, changed.text
                saved = await api.get(
                    secondary + grants,
                    params={**group, "resource_kind": "filesystem_namespace"},
                )
                assert saved.status_code == 200
                assert {
                    assignment["action"] for assignment in saved.json()["grants"]
                } == {
                    "discover",
                    "read",
                    "write",
                    "delete",
                }
                cleared = await api.patch(
                    secondary + grants,
                    params=group,
                    json={
                        **access,
                        "access": "none",
                        "expected_revision": namespace["revision"] + 1,
                    },
                    headers=instance,
                )
                assert cleared.status_code == 204, cleared.text
                assert (await api.get(grants, params=group)).json()["grants"] == []
            finally:
                details = await api.get(namespaces)
                assert details.status_code == 200
                (current,) = (
                    item
                    for item in details.json()["namespaces"]
                    if item["id"] == namespace["id"]
                )
                deleted = await api.request(
                    "DELETE",
                    f"{namespaces}/{namespace['id']}",
                    json={
                        "expected_revision": current["revision"],
                        "expected_root_revision": current["root_revision"],
                    },
                )
                assert deleted.status_code == 204
        finally:
            with workspace_client(runtime_endpoints) as workspace:
                delete_group(workspace, group_id)
