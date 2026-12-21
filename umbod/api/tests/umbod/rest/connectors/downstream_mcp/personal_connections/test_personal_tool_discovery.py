from dataclasses import dataclass

from tests.support.connector_grant_http import patch_connector_grants, register_group
from tests.umbod.core.connectors.downstream_mcp.personal_discovery_support import read_available
import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from umbod.config import AppConfig
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime import InMemoryPersonalMcpTransport
from umbod.core.connectors.downstream_mcp.models import DiscoveredToolWithoutOutputSchema, ToolIdentity
from umbod.core.connectors.downstream_mcp.personal.connections import CanonicalPrincipal, PersonalConnectionKey, ReplacePersonalAuthorization
from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import AbsentPersonalRefreshToken, ExpiringPersonalToken, PersonalOAuthGrant, authorize_personal_grant
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalRuntimeAuthorizationQuery, PersonalToolInventory
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationQuery
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test as create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, DownstreamMcpStores
from tests.persistence_runtime import create_inmemory_runtime
from tests.support.personal_oauth import create_personal_oauth_app
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.connectors.downstream_mcp.personal_connections.tools import get_personal_tool_transport

from .test_personal_connection_routes import PersonalApi, UserVerifier, _create_connector


@dataclass(frozen=True)
class DiscoveryApi(PersonalApi):
    factories: ConnectorApiDependencyFactories


@pytest.fixture
def discovery_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[DiscoveryApi]:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    settings = AppConfig(
        connector_store={"type": "inmemory"},
        connector_security={"configuration_secret": "test-runtime-root-secret"},
        rest={"metrics_enabled": False},
        admin_authentication={"mode": "jwt", "environment": "development", "required_membership": "admins", "membership_claim": "groups", "jwt_header_name": "X-Access"},
        mcp={"permission_group_claim": "groups"},
        personal_connections={"enabled": True, "oauth_enabled": False, "identity_namespace": "test:personal-api"},
    )
    factories = ConnectorApiDependencyFactories.from_settings(settings, create_inmemory_runtime(), [])
    app = create_personal_oauth_app(factories, UserVerifier())
    personal_app = next(route.app for route in app.routes if getattr(route, "path", "") == "/api/me")
    admin_headers = {"X-Access": json.dumps({"signature": "trusted", "claims": {"sub": "admin", "groups": ["admins"]}})}
    with TestClient(app) as client:
        connector_id = _create_connector(client, admin_headers, "discovery")
        client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish", headers=admin_headers).raise_for_status()
        register_group(client, "team", headers=admin_headers)
        patch_connector_grants(client, "team", {"connectors": [{"connector_id": connector_id, "permission_status": "enabled"}]}, headers=admin_headers)
        for subject in ("alice", "bob"):
            client.put(f"/api/me/connectors/mcp/{connector_id}/enablement", headers={"X-Access": subject}, json={"enabled": True}).raise_for_status()
        yield DiscoveryApi(client, settings, admin_headers, connector_id, personal_app, factories)


def query(api: PersonalApi, subject: str) -> PersonalRuntimeAuthorizationQuery:
    return PersonalRuntimeAuthorizationQuery(key=PersonalConnectionKey(principal=CanonicalPrincipal(namespace=api.settings.personal_connections.identity_namespace, subject=subject), connector_id=api.connector_id), group_ids=("team",), now=datetime.now(timezone.utc))


async def stores_with_grants(api: DiscoveryApi) -> DownstreamMcpStores:
    stores = await create_downstream_mcp_stores(api.settings.connector_security.configuration_secret, api.factories.persistence_runtime.database)
    configuration = await stores.personal_oauth_configurations.get(PersonalOAuthConfigurationQuery(connector_id=api.connector_id))
    now = datetime.now(timezone.utc) - timedelta(seconds=1)
    for subject in ("alice", "bob"):
        key = query(api, subject).key
        connection = await stores.personal_connections.get(key)
        grant = PersonalOAuthGrant(
            version=2, key=key, issuer="https://issuer.example", resource="https://tools.example/mcp", client_id="public-client",
            token_endpoint="https://issuer.example/token", redirect_uri="https://umbod.example/api/oauth/downstream-mcp/callback",
            client_mode="dynamic_public", token_endpoint_auth_method="none", requested_scopes=(), granted_scopes=(),
            configuration_revision=configuration.policy.revision, issued_at=now, lifetime=ExpiringPersonalToken(expires_at=now + timedelta(hours=1)),
            access_token=SecretStr("test-user-token-" + subject), refresh_token=AbsentPersonalRefreshToken(),
        )
        await stores.personal_connections.replace_authorization(ReplacePersonalAuthorization(key=key, expected_revision=connection.revision, authorization=authorize_personal_grant(grant)))
    return stores


def test_activation_can_select_a_previous_revision_after_empty_rediscovery(discovery_api: DiscoveryApi) -> None:
    api = discovery_api
    api.client.portal.call(stores_with_grants, api)
    transport = InMemoryPersonalMcpTransport()

    def provide_transport() -> InMemoryPersonalMcpTransport:
        return transport

    api.personal_app.dependency_overrides[get_personal_tool_transport] = provide_transport
    url = f"/api/admin/connectors/mcp/{api.connector_id}/personal-tools"
    capabilities = f"/api/admin/connectors/downstream_mcp/{api.connector_id}/capabilities?include=tools"
    tool = DiscoveredToolWithoutOutputSchema(
        identity=ToolIdentity(connector_id=api.connector_id, downstream_name="lookup"),
        title="alice", description="private", meta={"owner": "alice"}, input_schema={"type": "object"},
    )

    def discover(subject: str, *tools: DiscoveredToolWithoutOutputSchema) -> None:
        transport.inventories[query(api, subject).key] = PersonalToolInventory(tools=tools)
        api.client.post(api.url + "/tools/discovery", headers=api.headers(subject), json={}).raise_for_status()

    discover("alice", tool)
    discover("bob", tool.model_copy(update={"title": "bob"}))
    initial = api.client.get(url, headers=api.admin_headers)
    assert initial.headers["cache-control"] == "no-store"
    assert all(value not in initial.text for value in ("alice", "bob", "private", "test-user-token", "owner"))
    candidate, = initial.json()["candidates"]
    assert candidate["activation_status"] == "disabled"
    assert candidate["available"] is True
    assert initial.json()["tools"] == []
    operation = {"capability_key": "lookup", "fingerprint": candidate["fingerprint"], "activation_status": "enabled"}
    body = {"expected_revision": initial.json()["revision"], "operations": [operation]}
    non_admin = {"X-Access": '{"signature":"trusted","claims":{"sub":"alice","groups":["team"]}}'}
    assert api.client.get(url, headers=non_admin).status_code == 403
    assert api.client.put(url, headers=non_admin, json=body).status_code == 403
    assert api.client.get(url, headers=api.admin_headers).json() == initial.json()
    checkpoint = api.client.get("/system/events?after_sequence=0&limit=100").json()[-1]["sequence"]
    saved = api.client.put(url, headers=api.admin_headers, json=body)
    assert saved.status_code == 200
    assert saved.json()["candidates"] == [{**candidate, "activation_status": "enabled"}]
    assert api.client.put(url, headers=api.admin_headers, json=body).status_code == 409
    body["expected_revision"] = saved.json()["revision"]
    assert api.client.put(url, headers=api.admin_headers, json=body).json() == saved.json()
    events = api.client.get(f"/system/events?after_sequence={checkpoint}&limit=100").json()
    assert [entry["event"]["event_type"] for entry in events] == [
        "connector.configuration.changed", "connector.capability_activation.changed",
    ]
    patch_connector_grants(api.client, "team", {"capabilities": [{
        "connector_id": api.connector_id, "capability_kind": "tool", "capability_key": "lookup", "permission_status": "enabled",
    }]}, headers=api.admin_headers)
    grants_url = "/api/admin/permissions/group-grants?group_id=team"
    grants = api.client.get(grants_url, headers=api.admin_headers).json()["grants"]
    assert len(grants) == 2
    discover("bob", tool.model_copy(update={"execution": {"taskSupport": "optional"}}))
    pending = api.client.get(url, headers=api.admin_headers).json()
    assert pending["revision"] == saved.json()["revision"]
    assert len(pending["candidates"]) == 2
    new, = [item for item in pending["candidates"] if item["activation_status"] == "disabled"]
    operation["fingerprint"] = new["fingerprint"]
    discover("bob")
    assert api.client.get(url, headers=api.admin_headers).json() == pending
    discovery_count = len(transport.list_requests)
    switched = api.client.put(url, headers=api.admin_headers, json=body).json()
    assert switched["tools"] == [new["contract"]]
    active, = [item for item in switched["candidates"] if item["activation_status"] == "enabled"]
    assert active["fingerprint"] == new["fingerprint"]
    assert active["available"] is True
    retained = api.client.get(url, headers=api.admin_headers).json()
    assert retained == switched
    assert len(transport.list_requests) == discovery_count
    operation["activation_status"] = "disabled"
    body["expected_revision"] = retained["revision"]
    disabled = api.client.put(url, headers=api.admin_headers, json=body).json()
    assert disabled["revision"] != retained["revision"]
    assert disabled["tools"] == retained["tools"]
    assert all(item["activation_status"] == "disabled" for item in disabled["candidates"])
    patch = {"operation": "set_capability_activation", "capability_kind": "tool", "capability_key": "lookup", "activation_status": "enabled"}
    bypass = api.client.patch(capabilities, headers=api.admin_headers, json={"operations": [patch]})
    assert bypass.status_code == 422
    assert bypass.json()["detail"]["code"] == "personal_tool_revision_required"
    assert api.client.get(url, headers=api.admin_headers).json() == disabled
    assert api.client.get(grants_url, headers=api.admin_headers).json()["grants"] == grants


def test_verified_discovery_is_private_and_does_not_approve_or_execute(discovery_api: DiscoveryApi) -> None:
    api = discovery_api
    policy_url = f"/api/admin/connectors/mcp/{api.connector_id}/personal-tools"
    stores = api.client.portal.call(stores_with_grants, api)
    transport = InMemoryPersonalMcpTransport()
    observed = DiscoveredToolWithoutOutputSchema(identity=ToolIdentity(connector_id=api.connector_id, downstream_name="lookup"), title="Private Alice title", description="private-alice-description", input_schema={"type": "object", "properties": {"query": {"type": "string"}}})
    transport.inventories[query(api, "alice").key] = PersonalToolInventory(tools=(observed,))
    transport.inventories[query(api, "bob").key] = PersonalToolInventory(tools=())

    def provide_transport() -> InMemoryPersonalMcpTransport:
        return transport

    api.personal_app.dependency_overrides[get_personal_tool_transport] = provide_transport
    for subject in ("alice", "bob"):
        response = api.client.post(api.url + "/tools/discovery", headers=api.headers(subject), json={})
        assert response.status_code == 204
    assert len(api.client.portal.call(read_available, stores, query(api, "alice"))) == 1
    assert api.client.portal.call(read_available, stores, query(api, "bob")) == ()
    catalogue = api.client.portal.call(stores.catalogs.get, ConnectorIdQuery(connector_id=api.connector_id))
    assert not catalogue.found
    assert "private-alice" not in api.client.get(policy_url, headers=api.admin_headers).text
    assert transport.calls == []
    list_count = len(transport.list_requests)
    for subject, available in (("alice", True), ("bob", False)):
        assert api.client.get(api.url, headers=api.headers(subject)).json()["runtime_available"] is available
        selections = api.client.get("/api/me/connectors/mcp", headers=api.headers(subject)).json()["connectors"]
        assert next(item for item in selections if item["connector_id"] == api.connector_id)["runtime_available"] is available
    assert len(transport.list_requests) == list_count
    patch_connector_grants(api.client, "team", {"connectors": [{"connector_id": api.connector_id, "permission_status": "disabled"}]}, headers=api.admin_headers)
    assert len(api.client.portal.call(read_available, stores, query(api, "alice"))) == 1
    assert api.client.get(api.url, headers=api.headers("alice")).status_code == 404
