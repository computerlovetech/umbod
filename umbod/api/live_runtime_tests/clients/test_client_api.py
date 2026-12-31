import pytest
from uuid import uuid4

import httpx2

from live_runtime_tests.support.deletion import delete_group
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.group_target import group_target


@pytest.mark.live_development
def test_authenticated_profile_returns_identity_and_capabilities(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers) as client:
        public_response = client.get("/api/me/profile")
    assert public_response.status_code == 200
    assert public_response.json()["user"]["id"]
    assert public_response.json()["capabilities"] == {"administration": True}
    assert public_response.headers["cache-control"] == "no-store"


@pytest.mark.live_development
def test_native_bearer_client_can_read_public_api_contract(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers) as client:
        response = client.get("/api/admin/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/connectors/inventory" in paths


@pytest.mark.live_signed_identity
def test_native_bearer_client_can_register_permission_group(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = f"native-runtime-{uuid4()}"
    path = "/api/admin/groups"
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers) as client:
        response = client.post(path, json={"group_id": group_id})
        assert response.status_code == 204
        try:
            target = group_target(client, group_id)
            assert target.connectors(client) == {**target.identity, "connectors": [], "direct": []}
        finally:
            delete_group(client, group_id)


@pytest.mark.live_development
def test_cookie_mutation_without_browser_csrf_header_is_rejected(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    group_id = f"csrf-runtime-{uuid4()}"
    headers = {
        "Authorization": f"Bearer {runtime_endpoints.bearer_token}",
        "Cookie": "web-session=runtime-test",
        "Origin": "https://untrusted.invalid",
    }
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers) as client:
        response = client.post("/api/admin/groups", json={"group_id": group_id})
    assert response.status_code == 403
