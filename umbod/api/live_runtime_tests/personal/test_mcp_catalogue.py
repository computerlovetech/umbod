import pytest
from uuid import uuid4

import httpx2

from tests.support.connector_grant_http import patch_connector_grants, request_connector_grant_patch
from live_runtime_tests.support.deletion import delete_downstream
from live_runtime_tests.support.endpoints import RuntimeEndpoints

pytestmark = pytest.mark.live_signed_identity


def test_unvalidated_personal_mcp_is_not_exposed_to_end_users(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=90) as client:
        created = client.post("/api/admin/connectors/mcp/personal-oauth", json={
            "metadata": {
                "display_name": "Personal runtime", "capability_description": "Runtime personal catalogue verification",
                "public_path": f"/mcp/proxies/personal-{uuid4().hex}",
            },
            "configuration": {"endpoint_url": "https://personal-oauth-runtime.invalid/mcp"},
        })
        assert created.status_code == 201
        connector = created.json()["connector"]
        connector_id = connector["connector_id"]
        personal_url = f"/api/me/connectors/mcp/{connector_id}"
        try:
            assert connector["credential_configured"] is False
            assert connector["health"]["status"] == "unknown"
            assert client.get(personal_url).status_code == 404
            publication = client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish")
            assert publication.status_code == 409
            assert publication.json()["detail"]["code"] == "personal_oauth_setup_required"
            rejected = request_connector_grant_patch(client, "admin", {"connectors": [{
                "connector_id": connector_id, "permission_status": "enabled",
            }]})
            assert rejected.status_code == 404
            assert rejected.json() == {"detail": {"code": "connector_not_found"}}
            assert client.get(personal_url).status_code == 404
            assert client.put(personal_url + "/enablement", json={"enabled": True}).status_code == 404
            assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json()["publication_status"] == "unpublished"
        finally:
            patch_connector_grants(client, "admin", {"connectors": [{
                "connector_id": connector_id, "permission_status": "disabled",
            }]})
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/unpublish").status_code == 200
            delete_downstream(client, connector_id)
