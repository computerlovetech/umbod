from pydantic import SecretStr

from umbod.core.connectors.downstream_mcp.adapters.personal_runtime import InMemoryPersonalMcpTransport
from umbod.core.connectors.downstream_mcp.models import DiscoveredToolWithoutOutputSchema, ToolIdentity
from umbod.core.connectors.downstream_mcp.personal.connections import Authorized, ReplacePersonalAuthorization
from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import PersonalOAuthGrant, authorize_personal_grant
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalToolInventory
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.rest.connectors.downstream_mcp.personal_connections.tools import get_personal_tool_transport

from .test_personal_tool_discovery import DiscoveryApi, discovery_api, query, stores_with_grants

__all__ = ["discovery_api"]


async def replace_authorization(api: DiscoveryApi, stores: DownstreamMcpStores) -> None:
    connection = await stores.personal_connections.get(query(api, "alice").key)
    assert isinstance(connection.authorization, Authorized)
    grant = PersonalOAuthGrant.model_validate_json(connection.authorization.authorization.get_secret_value())
    replacement = grant.model_copy(update={"access_token": SecretStr("replacement-readiness-token")})
    await stores.personal_connections.replace_authorization(ReplacePersonalAuthorization(
        key=connection.key, expected_revision=connection.revision, authorization=authorize_personal_grant(replacement),
    ))


def test_replacement_hides_private_inventory_until_rediscovery(discovery_api: DiscoveryApi) -> None:
    api = discovery_api
    stores = api.client.portal.call(stores_with_grants, api)
    transport = InMemoryPersonalMcpTransport()
    observed = DiscoveredToolWithoutOutputSchema(identity=ToolIdentity(connector_id=api.connector_id, downstream_name="lookup"), title="Private lookup", description="Private owner descriptor", input_schema={"type": "object"})
    transport.inventories[query(api, "alice").key] = PersonalToolInventory(tools=(observed,))

    def provide_transport() -> InMemoryPersonalMcpTransport:
        return transport

    api.personal_app.dependency_overrides[get_personal_tool_transport] = provide_transport
    headers = api.headers("alice")
    api.client.post(api.url + "/tools/discovery", headers=headers, json={}).raise_for_status()
    assert api.client.get(api.url, headers=headers).json()["runtime_available"] is True

    api.client.portal.call(replace_authorization, api, stores)
    assert api.client.get(api.url, headers=headers).json()["runtime_available"] is False
    selections = api.client.get("/api/me/connectors/mcp", headers=headers).json()["connectors"]
    assert next(item for item in selections if item["connector_id"] == api.connector_id)["runtime_available"] is False
    assert len(transport.list_requests) == 1
    assert transport.calls == []

    api.client.post(api.url + "/tools/discovery", headers=headers, json={}).raise_for_status()
    assert api.client.get(api.url, headers=headers).json()["runtime_available"] is True
    assert len(transport.list_requests) == 2
    assert transport.calls == []
