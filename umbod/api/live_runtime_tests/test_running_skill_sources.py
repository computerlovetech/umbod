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


@pytest.mark.asyncio
async def test_running_sync_reports_unsupported_access_and_protects_manual_actions(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    path = "/api/admin/skill-sources"
    command = {
        "name": f"Kind manual sync {uuid4()}",
        "type": "github",
        "config": {
            "repository_url": "https://github.com/umbod-kind-fixture/nonexistent-skills",
            "ref": "main",
            "directory": ".",
            "access": {"type": "github_app", "connection_id": "unresolved-fixture"},
        },
    }
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    member = {"Authorization": f"Bearer {os.environ['UMBOD_TEST_MEMBER_BEARER_TOKEN']}"}
    async with httpx.AsyncClient(timeout=10) as api:
        created = await api.post(
            runtime_endpoints.api_base_url + path, json=command, headers=admin
        )
        assert created.status_code == 201
        sync = (
            os.environ["UMBOD_TEST_API_B_BASE_URL"]
            + created.headers["Location"]
            + "/sync"
        )
        status = await api.get(sync, headers=admin)
        assert status.status_code == 200
        assert status.json() == {
            "configuration_version": 1,
            "published": {"kind": "unpublished"},
        }

        previews = f"{sync}/previews"
        version = {"expected_configuration_version": 1}
        denied = await api.post(previews, json=version, headers=member)
        assert denied.status_code == 403
        result = await api.post(previews, json=version, headers=admin)
        assert result.status_code == 422
        assert result.json() == {"detail": {"code": "unsupported_access"}}

        publish = f"{previews}/{uuid4()}/publish"
        denied_publish = await api.post(publish, headers=member)
        assert denied_publish.status_code == 403
        missing_preview = await api.post(publish, headers=admin)
        assert missing_preview.status_code == 409
        assert missing_preview.json() == {"detail": {"code": "candidate_not_pending"}}
