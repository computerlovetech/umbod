from collections.abc import Iterator
from uuid import uuid4

import httpx2
import pytest

from tests.support.connector_grant_http import patch_connector_grants
from live_runtime_tests.support.endpoints import RuntimeEndpoints


CLIENT_SECRET = "runtime-client-secret-must-not-be-reflected"
ROTATED_CLIENT_SECRET = "runtime-rotated-client-secret-must-not-be-reflected"


def _confidential_settings(secret: str) -> dict[str, object]:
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
) -> Iterator[tuple[httpx2.Client, str]]:
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers) as client:
        created = client.post("/api/admin/connectors/mcp/personal-oauth", json={
            "metadata": {
                "display_name": "Personal provider policy runtime",
                "capability_description": "Scoped configured-client policy verification",
                "public_path": f"/mcp/proxies/policy-{uuid4().hex}",
            },
            "configuration": {
                "endpoint_url": "https://personal-runtime.kind.invalid/mcp",
                "oauth_configuration": _confidential_settings(CLIENT_SECRET),
            },
        })
        assert created.status_code == 201
        assert CLIENT_SECRET not in created.text
        assert created.json()["credential_configured"] is False
        connector_id = created.json()["connector_id"]
        admin_url = f"/api/admin/connectors/mcp/{connector_id}"
        try:
            setup_url = admin_url + "/personal-oauth/setup"
            setup = client.get(setup_url).json()
            validated = client.post(setup_url + "/validation", json={"expected_revision": setup["revision"]})
            assert validated.status_code == 200
            assert validated.json()["state"]["status"] == "validated"
            assert CLIENT_SECRET not in validated.text
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 200
            patch_connector_grants(client, "admin", {"connectors": [{
                "connector_id": connector_id, "permission_status": "enabled",
            }]})
            yield client, connector_id
        finally:
            permissions = client.get(
                "/api/admin/permissions/group-grants",
                params={"group_id": "admin", "resource_kind": "connector_capability"},
            )
            assert permissions.status_code == 200
            retained = [{
                "connector_id": connector_id,
                "capability_kind": resource["capability_kind"],
                "capability_key": resource["capability_key"],
                "permission_status": "disabled",
            } for grant in permissions.json()["grants"]
                if (resource := grant["resource"])["connector_id"] == connector_id]
            patch_connector_grants(client, "admin", {
                "capabilities": retained,
                "connectors": [{"connector_id": connector_id, "permission_status": "disabled"}],
            })
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/unpublish").status_code == 200
            assert client.delete(admin_url).status_code == 204
