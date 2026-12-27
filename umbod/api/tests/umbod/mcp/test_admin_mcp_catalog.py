from datetime import UTC, datetime

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.administrator.connector_configuration import ConnectorReference
from umbod.core.administrator.connector_configuration.catalog import ConnectorConfigurationCatalog
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt, DiscoveredResource, DiscoveredResourceTemplate,
    DiscoveredToolWithoutOutputSchema, NoAuthConnectorDefinition, ToolCatalogSnapshot,
    ToolIdentity,
)
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test as create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ReplaceToolCatalog, SaveConnectorDefinition,
)
from umbod.mcp.administrator.connector_configuration import AdministratorConfigurationCatalog


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot_present", [True, False])
async def test_administrator_catalog_reads_only_requested_persisted_downstream_snapshot(
    snapshot_present: bool,
) -> None:
    runtime = await prepared_inmemory_runtime()
    stores = await create_downstream_mcp_stores("test-secret", runtime.database)
    for identifier in ("inventory", "other"):
        await stores.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
            connector_id=identifier, display_name=identifier, tool_name_prefix="PublicPrefix",
            endpoint_url=f"https://{identifier}.example.test/mcp",
        )))
        if identifier == "inventory" and not snapshot_present:
            continue
        await stores.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
            connector_id=identifier, discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
            tools=(DiscoveredToolWithoutOutputSchema(
                identity=ToolIdentity(connector_id=identifier, downstream_name="list_items"),
                title="List", description="List items", input_schema={"type": "object"},
            ),),
            prompts=(DiscoveredPrompt(name="summary", title="Summary", description="Summary", arguments=()),),
            resources=(DiscoveredResource(name="Fixed", title="Fixed", uri="data://inventory", description="Fixed"),),
            resource_templates=(DiscoveredResourceTemplate(name="Template", title="Template", uri_template="data://inventory/{item}", description="Template"),),
        )))
    stores = await create_downstream_mcp_stores("test-secret", runtime.database)
    catalog: ConnectorConfigurationCatalog = AdministratorConfigurationCatalog(
        stores.definitions, stores.catalogs,
    )
    connector = ConnectorReference(connector_kind="downstream_mcp", connector_id="inventory")
    assert await catalog.has_connector(connector)
    expected = tuple(
        CapabilityIdentity(
            connector_kind="downstream_mcp", connector_id="inventory",
            capability_kind=kind, capability_key=key,
        ) for kind, key in (
            ("tool", "list_items"), ("prompt", "summary"),
            ("resource", "data://inventory"), ("resource_template", "data://inventory/{item}"),
        )
    ) if snapshot_present else ()
    assert await catalog.list_capabilities(connector) == expected
    assert not await stores.publishing.is_published("inventory")
    missing = ConnectorReference(connector_kind="downstream_mcp", connector_id="missing")
    assert not await catalog.has_connector(missing)
    assert await catalog.list_capabilities(missing) == ()
    await runtime.shutdown()
