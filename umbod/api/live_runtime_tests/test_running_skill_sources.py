import os
from uuid import uuid4

import httpx
import pytest

from conftest import RuntimeEndpoints


@pytest.mark.asyncio
async def test_running_skill_sources_reject_unsupported_access_before_persisting(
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
    async with httpx.AsyncClient(timeout=10) as api:
        endpoint = runtime_endpoints.api_base_url + path
        for url in (f"{endpoint}/validate", endpoint):
            assert (await api.post(url, json=command)).status_code == 401
            assert (
                await api.post(url, json=command, headers=member)
            ).status_code == 403
            rejection = await api.post(url, json=command, headers=admin)
            assert rejection.status_code == 422
            assert rejection.json() == {"detail": {"code": "unsupported_access"}}

        saved = await api.get(secondary_api + path, headers=admin)

    assert saved.status_code == 200
    assert all(item["name"] != name for item in saved.json()["items"])


@pytest.mark.asyncio
async def test_running_skill_grants_require_admin_and_read_a_shared_registered_group(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = f" Kind/skill-grants/{uuid4().hex} "
    group = {"group_id": group_id}
    groups = "/api/admin/groups"
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    member = {"Authorization": f"Bearer {os.environ['UMBOD_TEST_MEMBER_BEARER_TOKEN']}"}
    secondary = os.environ["UMBOD_TEST_API_B_BASE_URL"]
    endpoint = secondary + "/api/admin/permissions/skill-grants"
    async with httpx.AsyncClient(base_url=runtime_endpoints.api_base_url, timeout=10) as api:
        registered = await api.post(groups, json=group, headers=admin)
        assert registered.status_code == 204
        try:
            visible = await api.get(endpoint, params=group, headers=admin)
            assert visible.status_code == 200
            assert visible.headers["Cache-Control"] == "no-store"
            assert visible.json() == {"group_id": group_id, "items": []}
            assert (await api.get(endpoint, params=group)).status_code == 401
            assert (
                await api.get(endpoint, params=group, headers=member)
            ).status_code == 403
        finally:
            removed = await api.request("DELETE", groups, json=group, headers=admin)
            assert removed.status_code == 204
