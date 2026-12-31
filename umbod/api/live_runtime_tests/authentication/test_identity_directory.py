from uuid import UUID, uuid4

import httpx2
import jwt
import pytest

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.user_grants import USER_DIRECTORY, observed_user_id


@pytest.mark.live_development
def test_development_identity_observation_is_skipped_without_mutation(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    if jwt.get_unverified_header(runtime_endpoints.bearer_token).get("alg") != "none":
        pytest.skip("Requires the runner's development-authentication phase")
    headers = {"Authorization": "Bearer " + runtime_endpoints.bearer_token}
    with httpx2.Client(
        base_url=runtime_endpoints.api_base_url, headers=headers, timeout=30
    ) as client:
        groups = client.get("/api/admin/identity-directory/groups")
        assert groups.status_code == 200, groups.text
        assert client.post("/api/me/identity-observations").status_code == 204
        for path in (USER_DIRECTORY, f"{USER_DIRECTORY}/{uuid4().hex}"):
            denied = client.get(path)
            assert denied.status_code == 401
            assert denied.headers["Cache-Control"] == "no-store"
        assert (
            client.get("/api/admin/identity-directory/groups").json() == groups.json()
        )


@pytest.mark.live_signed_identity
@pytest.mark.asyncio
async def test_signed_identity_observation_and_admin_directory(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    if jwt.get_unverified_header(runtime_endpoints.bearer_token).get("alg") != "RS256":
        pytest.skip("Requires the runner's signed personal-runtime phase")
    headers = {"Authorization": "Bearer " + runtime_endpoints.bearer_token}
    with httpx2.Client(
        base_url=runtime_endpoints.api_base_url, headers=headers, timeout=30
    ) as client:
        registered = client.get("/api/admin/groups")
        assert registered.status_code == 200, registered.text
        user_id = await observed_user_id(client, client, "Kind Alice")
        assert UUID(user_id).hex == user_id
        profile = {"user_id": user_id, "name": "Kind Alice"}
        assert client.post("/api/me/identity-observations").status_code == 204
        repeated = client.get(USER_DIRECTORY, params={"query": "kind alice", "limit": 1})
        assert repeated.status_code == 200
        assert repeated.json() == {"users": [profile], "has_more": False}
        selected = client.get(f"{USER_DIRECTORY}/{user_id}")
        assert selected.status_code == 200
        assert selected.headers["Cache-Control"] == "no-store"
        assert selected.json() == profile
        groups = client.get("/api/admin/identity-directory/groups")
        assert groups.status_code == 200, groups.text
        assert set(groups.json()) == {"issuer", "claim", "groups", "has_more"}
        assert groups.json()["groups"]
        assert client.get("/api/admin/groups").json() == registered.json()
        assert (
            client.post(
                "/api/me/identity-observations", json={"groups": ["injected"]}
            ).status_code
            == 422
        )
        assert (
            client.get("/api/admin/identity-directory/groups?limit=101").status_code
            == 422
        )
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, timeout=30) as anonymous:
        assert anonymous.post("/api/me/identity-observations").status_code == 401
        assert anonymous.get(USER_DIRECTORY).status_code == 401
