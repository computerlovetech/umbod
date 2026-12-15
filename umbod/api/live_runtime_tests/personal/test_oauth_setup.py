from uuid import uuid4

import httpx
import pytest

from tests.support.connector_grant_http import patch_connector_grants
from live_runtime_tests.support.endpoints import RuntimeEndpoints

pytestmark = pytest.mark.live_signed_identity


ISSUER = "https://personal-runtime.kind.invalid"


def test_check_access_reports_oauth_with_anonymous_initialization_rejected(runtime_endpoints: RuntimeEndpoints) -> None:
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    endpoint = ISSUER + "/mcp"
    with httpx.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=90) as client:
        response = client.post("/api/admin/connectors/mcp/check-access", json={"endpoint_url": endpoint})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["anonymous_initialization"] == {"kind": "anonymous_access_rejected", "status_code": 401}
    assert result["oauth"]["kind"] == "oauth_discovered"
    assert result["oauth"]["metadata"]["endpoint_url"] == endpoint
    assert result["oauth"]["metadata"]["issuer_url"] == ISSUER


@pytest.mark.parametrize("metadata_mode,automatic_registration,methods,proposal_kind,proposal_method", [
    ("preview_oauth", "available", ["none", "client_secret_basic"], "dynamic_public", ""),
    ("preview_openid", "available", ["none", "client_secret_basic"], "dynamic_public", ""),
    ("preview_no_registration", "unavailable", ["none", "client_secret_basic"], "unavailable", ""),
    ("confidential_only", "available", ["client_secret_post", "client_secret_basic"], "dynamic_confidential", "client_secret_basic"),
    ("confidential_basic", "available", ["client_secret_basic"], "dynamic_confidential", "client_secret_basic"),
    ("confidential_post", "available", ["client_secret_post"], "dynamic_confidential", "client_secret_post"),
])
def test_unsaved_discovery_reads_metadata_without_registration_or_inventory_changes(
    runtime_endpoints: RuntimeEndpoints, metadata_mode: str, automatic_registration: str,
    methods: list[str], proposal_kind: str, proposal_method: str, personal_provider: httpx.Client,
) -> None:
    provider = personal_provider
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=90) as client:
        before_inventory = {connector["connector_id"] for connector in client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json()["downstream_mcp"]["connectors"]}
        changed = provider.post("/control", json={"owner": "metadata", "mode": metadata_mode})
        assert changed.status_code == 200
        before = changed.json()
        try:
            discovered = client.post("/api/admin/connectors/mcp/personal-oauth/discovery", json={
                "endpoint_url": ISSUER + "/mcp", "issuer_selection": {"kind": "automatic"},
            })
            assert discovered.status_code == 200
            assert discovered.headers["cache-control"] == "no-store"
            document = discovered.json()
            proposal = document.pop("automatic_client")
            assert proposal["kind"] == proposal_kind
            if proposal_kind != "unavailable":
                assert proposal["approved_issuers"] == [ISSUER]
            if proposal_method:
                assert proposal["token_endpoint_auth_method"] == proposal_method
            assert "client_id" not in proposal
            assert "client_secret" not in proposal
            assert document == {
                "kind": "discovered", "endpoint_url": ISSUER + "/mcp", "issuer_url": ISSUER,
                "available_scopes": ["read"], "scope_source": "resource",
                "automatic_registration": automatic_registration,
                "token_endpoint_auth_methods": methods,
            }
            assert provider.get("/control").json() == before
            after_inventory = {connector["connector_id"] for connector in client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json()["downstream_mcp"]["connectors"]}
            assert after_inventory == before_inventory
        finally:
            assert provider.post("/control", json={"owner": "metadata", "mode": "normal"}).status_code == 200


def test_default_scopes_are_approved_and_validated_before_publication_without_login(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx.Client,
) -> None:
    provider = personal_provider
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=90) as client:
        created = client.post("/api/admin/connectors/mcp/personal-oauth", json={
            "metadata": {
                "display_name": "Controlled setup validation",
                "capability_description": "Login-free personal OAuth setup",
                "public_path": "/mcp/proxies/setup-" + uuid4().hex[:20],
            },
            "configuration": {
                "endpoint_url": ISSUER + "/mcp",
                "oauth_configuration": {"requested_scopes": [], "client": {"kind": "dynamic_public"}},
            },
        })
        assert created.status_code == 201
        connector_id = created.json()["connector_id"]
        admin = f"/api/admin/connectors/mcp/{connector_id}"
        policy_url = admin + "/personal-oauth"
        setup = policy_url + "/setup"
        personal = f"/api/me/connectors/mcp/{connector_id}"
        try:
            before = provider.get("/control").json()
            policy = client.get(policy_url).json()
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 409
            discovered = client.post(setup + "/discovery", json={"expected_revision": client.get(setup).json()["revision"]})
            assert discovered.status_code == 200
            assert discovered.json()["state"]["discovery"]["available_scopes"] == ["read"]
            assert provider.get("/control").json()["registrations"] == before["registrations"]
            unapproved = client.post(setup + "/validation", json={"expected_revision": client.get(setup).json()["revision"]})
            assert unapproved.status_code == 200
            assert unapproved.json()["state"]["status"] == "validated"
            assert unapproved.json()["state"]["result"]["scope_source"] == "not_checked"
            assert unapproved.json()["state"]["result"]["returned_scopes"] == []
            assert "kind-personal-client" not in unapproved.text
            assert client.get(policy_url).json()["requested_scopes"] == []
            assert provider.get("/control").json() == before
            approved = client.put(policy_url, json={
                "expected_revision": policy["revision"],
                "settings": {"requested_scopes": ["read"], "client": {"kind": "dynamic_public", "approved_issuers": [ISSUER]}},
            })
            assert approved.status_code == 200
            assert client.get(policy_url).json()["client"] == {"kind": "dynamic_public", "approved_issuers": [ISSUER]}
            required = client.get(setup).json()
            assert required["state"]["status"] == "required"
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 409
            validated = client.post(setup + "/validation", json={"expected_revision": required["revision"]})
            assert validated.status_code == 200
            assert validated.json()["state"]["status"] == "validated"
            assert validated.json()["state"]["result"]["scope_source"] == "not_checked"
            assert validated.json()["state"]["result"]["returned_scopes"] == []
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 200
            patch_connector_grants(client, "admin", {"connectors": [{"connector_id": connector_id, "permission_status": "enabled"}]})
            selected = client.get(personal)
            assert selected.status_code == 200
            assert selected.json()["enabled"] is False
            assert selected.json()["has_authorization"] is False
            enabled = client.put(personal + "/enablement", json={"enabled": True})
            assert enabled.status_code == 200
            assert enabled.json()["has_authorization"] is False
            after = provider.get("/control").json()
            assert after == before
            changed = client.put(policy_url, json={
                "expected_revision": approved.json()["revision"],
                "settings": {"requested_scopes": [], "client": {"kind": "dynamic_public"}},
            })
            assert changed.status_code == 200
            assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json()["publication_status"] == "unpublished"
            assert client.get(personal).status_code == 404
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 409
        finally:
            patch_connector_grants(client, "admin", {"connectors": [{"connector_id": connector_id, "permission_status": "disabled"}]})
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/unpublish").status_code == 200
            assert client.delete(admin).status_code == 204
