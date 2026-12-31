from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.umbod.rest.user_catalogue.query_budget_support import QueryCounts
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredServerIcon, DiscoveredToolWithoutOutputSchema, NoAuthConnectorDefinition,
    NoAuthCredentialState, ToolCatalogSnapshot, ToolIdentity,
)
from umbod.core.connectors.downstream_mcp.stores import (
    DownstreamMcpStores, ReplaceToolCatalog, SaveConnectorDefinition, SaveCredential,
)
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from umbod.core.persistence import PersistenceRuntime
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.mcp_permissions.schemas import AssignablePermissionTargetsResponse


AdminPermissionHttp = tuple[TestClient, FastAPI, ConnectorApiDependencyFactories, QueryCounts]


def read_assignable_targets(
    client: TestClient, counts: QueryCounts,
) -> AssignablePermissionTargetsResponse:
    counts.reset()
    response = client.get("/api/admin/permissions/assignable-targets")
    assert response.status_code == 200, response.text
    assert not counts.writes
    assert counts.schema_calls == 0
    return AssignablePermissionTargetsResponse.model_validate(response.json())


def assert_shared_targets(
    targets: AssignablePermissionTargetsResponse, keys: set[str],
) -> None:
    assert [connector.model_dump() for connector in targets.connectors] == (
        [{
            "connector_id": "shared", "display_name": "Shared", "icon_url": "",
            "direct_only": False, "exposure": {"revision": 0, "default_mode": "direct"},
        }] if keys else []
    )
    assert [capability.model_dump() for capability in targets.capabilities] == [
        {
            "connector_id": "shared", "capability_kind": "tool",
            "capability_key": key, "display_name": key, "description": key,
        }
        for key in sorted(keys)
    ]


SHARED_ICON_URL = "data:image/svg+xml;base64,PHN2Zy8+"
DEFAULT_RESPONSE = ("get_default_response", "Default response")
SHARED_TOOLS = (("echo", "Echo"), DEFAULT_RESPONSE)


async def define_shared_connector(runtime: PersistenceRuntime) -> DownstreamMcpStores:
    stores = await create_downstream_mcp_stores_for_test("permissions-test-secret", runtime.database)
    await stores.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
        connector_id="test", display_name="Test Connector", tool_name_prefix="test",
        endpoint_url="https://example.invalid/mcp",
    )))
    await stores.credentials.save(SaveCredential(credential=NoAuthCredentialState(connector_id="test")))
    return stores


async def replace_shared_catalog(
    stores: DownstreamMcpStores, tools: tuple[tuple[str, str], ...],
) -> None:
    await stores.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
        connector_id="test", discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
        server_icons=(DiscoveredServerIcon(src=SHARED_ICON_URL),),
        tools=tuple(DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id="test", downstream_name=key),
            title=title, description=title, input_schema={"type": "object"},
        ) for key, title in tools),
    )))


def discover_shared_tools(client: TestClient, runtime: PersistenceRuntime) -> None:
    assert client.portal is not None
    stores = client.portal.call(define_shared_connector, runtime)
    client.portal.call(replace_shared_catalog, stores, SHARED_TOOLS)
