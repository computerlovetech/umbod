import os
from uuid import uuid4

import httpx
import pytest

from conftest import RuntimeEndpoints


@pytest.mark.asyncio
async def test_running_admin_can_configure_a_github_source_without_importing(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    path = "/api/admin/skill-sources"
    command = {
        "name": f"Kind skills {uuid4()}",
        "type": "github",
        "config": {
            "repository_url": "https://github.com/umbod-kind-fixture/nonexistent-skills",
            "ref": "main",
            "directory": "skills",
            "access": {"type": "github_app", "connection_id": "unresolved-fixture"},
        },
    }
    secondary_api = os.environ["UMBOD_TEST_API_B_BASE_URL"]
    member_bearer = os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"]
    async with httpx.AsyncClient(timeout=10) as api:
        endpoint = runtime_endpoints.api_base_url + path
        unauthenticated = await api.post(endpoint, json=command)
        assert unauthenticated.status_code == 401
        non_admin = await api.post(
            endpoint, json=command, headers={"Authorization": f"Bearer {member_bearer}"}
        )
        assert non_admin.status_code == 403

        headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
        created = await api.post(endpoint, json=command, headers=headers)
        assert created.status_code == 201
        fetched = await api.get(
            secondary_api + created.headers["Location"], headers=headers
        )

    assert fetched.status_code == 200
    assert fetched.json() == {
        **command,
        "id": created.json()["id"],
        "configuration_version": 1,
    }
