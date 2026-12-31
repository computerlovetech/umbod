from uuid import uuid4

import httpx2
import pytest

from live_runtime_tests.support.group_target import group_target
from live_runtime_tests.support.deletion import delete_downstream
from live_runtime_tests.support.endpoints import RuntimeEndpoints

pytestmark = pytest.mark.live_signed_identity


ISSUER = "https://personal-runtime.kind.invalid"


def test_check_access_reports_oauth_with_anonymous_initialization_rejected(runtime_endpoints: RuntimeEndpoints) -> None:
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    endpoint = ISSUER + "/mcp"
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=90) as client:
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
    methods: list[str], proposal_kind: str, proposal_method: str, personal_provider: httpx2.Client,
) -> None:
    provider = personal_provider
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=90) as client:
        before_inventory = {connector["id"] for connector in client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json()["items"][0]["connectors"]}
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
            assert provider.get("/control").json() == {**before, "metadata_requests": before["metadata_requests"] + 1}
            after_inventory = {connector["id"] for connector in client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json()["items"][0]["connectors"]}
            assert after_inventory == before_inventory
        finally:
            assert provider.post("/control", json={"owner": "metadata", "mode": "normal"}).status_code == 200


def test_saves_check_oauth_without_accepting_metadata_or_publishing_or_signing_in(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    provider = personal_provider
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=90) as client:
        before = provider.get("/control").raise_for_status().json()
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
        overview = created.json()
        connector_id = overview["connector"]["connector_id"]
        admin = f"/api/admin/connectors/mcp/{connector_id}"
        policy_url = admin + "/personal-oauth"
        personal = f"/api/me/connectors/mcp/{connector_id}"
        target = group_target(client, "admin")
        try:
            assert created.headers["cache-control"] == "no-store"
            assert overview["outcome"] == "ready"
            assert overview["connector"]["publication_status"] == "unpublished"
            assert overview["policy"]["requested_scopes"] == []
            assert overview["policy"]["client"] == {"kind": "dynamic_public"}
            state = overview["setup"]["state"]
            assert state["status"] == "validated"
            assert state["result"]["discovery"]["available_scopes"] == ["read"]
            assert state["result"]["scope_source"] == "not_checked"
            assert state["result"]["returned_scopes"] == []
            assert "kind-personal-client" not in created.text
            assert client.get(policy_url).json()["setup"] == overview["setup"]
            assert provider.get("/control").json() == {**before, "metadata_requests": before["metadata_requests"] + 1}
            approved = client.put(policy_url, json={
                "expected_revision": overview["policy"]["revision"],
                "settings": {"requested_scopes": ["read"], "client": {"kind": "dynamic_public", "approved_issuers": [ISSUER]}},
            })
            assert approved.status_code == 200
            saved = approved.json()
            assert saved["outcome"] == "ready"
            assert saved["policy"]["client"] == {"kind": "dynamic_public", "approved_issuers": [ISSUER]}
            assert saved["setup"]["policy_revision"] == saved["policy"]["revision"]
            stale = client.post(policy_url + "/check", json={"expected_revision": overview["setup"]["revision"]})
            assert stale.status_code == 409
            assert stale.json()["detail"]["code"] == "personal_oauth_setup_conflict"
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 200
            target.patch_connectors(client, {"connectors": [{"connector_id": connector_id, "permission_status": "enabled"}]})
            selected = client.get(personal)
            assert selected.status_code == 200
            assert selected.json()["enabled"] is False
            assert selected.json()["has_authorization"] is False
            enabled = client.put(personal + "/enablement", json={"enabled": True})
            assert enabled.status_code == 200
            assert enabled.json()["has_authorization"] is False
            after = provider.get("/control").json()
            assert after == {**before, "metadata_requests": before["metadata_requests"] + 2}
            wrong_issuer = ISSUER + "/other"
            changed = client.put(policy_url, json={
                "expected_revision": saved["policy"]["revision"],
                "settings": {"requested_scopes": [], "client": {
                    "kind": "preconfigured_public", "issuer_url": wrong_issuer, "client_id": "review-client",
                }},
            })
            assert changed.status_code == 200
            review = changed.json()
            assert review["outcome"] == "changes_required"
            assert review["policy"]["client"]["issuer_url"] == wrong_issuer
            assert review["setup"]["state"]["status"] == "discovered"
            assert review["setup"]["state"]["discovery"]["issuer_url"] == ISSUER
            assert client.get(policy_url).json()["setup"] == review["setup"]
            assert provider.get("/control").json() == {**after, "metadata_requests": after["metadata_requests"] + 2}
            assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json()["publication_status"] == "unpublished"
            assert client.get(personal).status_code == 404
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 409
        finally:
            target.patch_connectors(client, {"connectors": [{"connector_id": connector_id, "permission_status": "disabled"}]})
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/unpublish").status_code == 200
            delete_downstream(client, connector_id)
