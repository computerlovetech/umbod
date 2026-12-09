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
