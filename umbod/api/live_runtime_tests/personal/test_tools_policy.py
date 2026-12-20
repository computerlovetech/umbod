import pytest
import httpx2

from live_runtime_tests.personal.test_mcp_execution import activate, authorize, discover, grant_tools, personal_clients, policy_url
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.mcp import checked

pytestmark = pytest.mark.live_signed_identity


def test_personal_tool_revision_change_preserves_activation_and_capability_grants(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    with personal_clients(runtime_endpoints, personal_provider) as (client, _, connector_id):
        url = policy_url(connector_id)
        assert checked(client.get(url))["candidates"] == []
        checked(personal_provider.post("/control", json={"owner": "alice", "mode": "normal"}))
        authorize(client, personal_provider, connector_id, "alice")
        discover(client, connector_id)
        activate(client, connector_id, "enabled", "echo_owner")
        grant_tools(client, connector_id, "enabled", "echo_owner")
        saved = checked(client.get(url))
        try:
            checked(personal_provider.post("/control", json={"owner": "alice", "mode": "change_echo"}))
            discover(client, connector_id)
            activate(client, connector_id, "enabled", "echo_owner")
            changed = checked(client.get(url))
            assert changed["revision"] != saved["revision"]
            assert changed["tools"][0]["input_schema"] != saved["tools"][0]["input_schema"]
            activations = checked(client.get(f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools"))
            assert activations["tools"][0]["activation_status"] == "enabled"
            grants = checked(client.get("/api/admin/permissions/group-grants", params={"group_id": "admin"}))["grants"]
            assert {"resource": {"kind": "connector", "connector_id": connector_id}, "action": "access"} in grants
            assert {"resource": {
                "kind": "connector_capability", "connector_id": connector_id,
                "capability_kind": "tool", "capability_key": "echo_owner",
            }, "action": "use"} in grants
            selection = checked(client.get(f"/api/me/connectors/mcp/{connector_id}"))
            assert selection["enabled"] is True
            assert selection["runtime_available"] is True
            active, = [item for item in changed["candidates"] if item["activation_status"] == "enabled"]
            operation = {"capability_key": "echo_owner", "fingerprint": active["fingerprint"], "activation_status": "disabled"}
            assert client.put(url, json={"expected_revision": saved["revision"], "operations": [operation]}).status_code == 409
        finally:
            checked(personal_provider.post("/control", json={"owner": "alice", "mode": "normal"}))


def test_personal_tool_policy_validation_and_cookie_checks_are_secret_free(personal_policy_client: tuple[httpx2.Client, str]) -> None:
    client, connector_id = personal_policy_client
    url = f"/api/admin/connectors/mcp/{connector_id}/personal-tools"
    initial = client.get(url).json()
    operation = {"capability_key": "lookup", "fingerprint": "a" * 64, "activation_status": "enabled"}
    body = {"expected_revision": initial["revision"], "operations": [operation], "client_secret": "runtime-client-secret-must-not-be-reflected"}
    invalid = client.put(url, json=body)
    assert invalid.status_code == 422
    assert "runtime-client-secret-must-not-be-reflected" not in invalid.text
    rejected = client.put(url, headers={"Cookie": "session=runtime", "Origin": "https://untrusted.invalid"}, json={"expected_revision": initial["revision"], "operations": [operation]})
    assert rejected.status_code == 403
    assert client.get(url).json() == initial


def test_personal_discovery_never_substitutes_admin_client_credentials(personal_policy_client: tuple[httpx2.Client, str]) -> None:
    client, connector_id = personal_policy_client
    url = f"/api/admin/connectors/mcp/{connector_id}/personal-tools"
    assert checked(client.get(url))["candidates"] == []
    personal_url = f"/api/me/connectors/mcp/{connector_id}"
    assert client.put(personal_url + "/enablement", json={"enabled": True}).status_code == 200
    denied = client.post(personal_url + "/tools/discovery", json={})
    assert denied.status_code == 409
    assert "127.0.0.1" not in denied.text
    assert "runtime-client-secret-must-not-be-reflected" not in denied.text
    invalid = client.post(personal_url + "/tools/discovery", json={"owner": "other", "authorization": "runtime-client-secret-must-not-be-reflected"})
    assert invalid.status_code == 422
    assert "runtime-client-secret-must-not-be-reflected" not in invalid.text
    with httpx2.Client(base_url=str(client.base_url)) as anonymous:
        assert anonymous.post(personal_url + "/tools/discovery", json={}).status_code == 401
