from collections.abc import Iterator
from uuid import uuid4

import httpx2
import pytest

from live_runtime_tests.support.group_target import GroupTarget, group_target
from live_runtime_tests.support.deletion import delete_downstream
from live_runtime_tests.support.endpoints import RuntimeEndpoints


CLIENT_SECRET = "runtime-client-secret-must-not-be-reflected"
ROTATED_CLIENT_SECRET = "runtime-rotated-client-secret-must-not-be-reflected"


def confidential_settings(secret: str) -> dict[str, object]:
    return {
        "requested_scopes": ["documents.read"],
        "client": {
            "kind": "preconfigured_confidential",
            "issuer_url": "https://personal-runtime.kind.invalid",
            "client_id": "runtime-personal-client",
            "token_endpoint_auth_method": "client_secret_basic",
            "client_secret": secret,
        },
    }


@pytest.fixture
def personal_policy_client(
    runtime_endpoints: RuntimeEndpoints,
) -> Iterator[tuple[httpx2.Client, str, GroupTarget]]:
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers) as client:
        target = group_target(client, "admin")
        created = client.post("/api/admin/connectors/mcp/personal-oauth", json={
            "metadata": {
                "display_name": "Personal provider policy runtime",
                "capability_description": "Scoped configured-client policy verification",
                "public_path": f"/mcp/proxies/policy-{uuid4().hex}",
            },
            "configuration": {
                "endpoint_url": "https://personal-runtime.kind.invalid/mcp",
                "oauth_configuration": confidential_settings(CLIENT_SECRET),
            },
        })
        assert created.status_code == 201
        overview = created.json()
        connector_id = overview["connector"]["connector_id"]
        try:
            assert CLIENT_SECRET not in created.text
            assert overview["connector"]["credential_configured"] is False
            assert overview["outcome"] == "ready"
            assert overview["setup"]["state"]["status"] == "validated"
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 200
            target.patch_connectors(client, {"connectors": [{
                "connector_id": connector_id, "permission_status": "enabled",
            }]})
            yield client, connector_id, target
        finally:
            retained = [
                {**resource, "permission_status": "disabled"} for resource in target.connectors(client)["direct"]
                if resource["connector_id"] == connector_id
            ]
            target.patch_connectors(client, {
                "capabilities": retained,
                "connectors": [{"connector_id": connector_id, "permission_status": "disabled"}],
            })
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/unpublish").status_code == 200
            delete_downstream(client, connector_id)
