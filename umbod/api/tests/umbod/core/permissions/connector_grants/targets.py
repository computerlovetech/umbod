from datetime import UTC, datetime

from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from umbod.core.activation.domain import ActivationStatus, CapabilityRef
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.agent_tokens import PublicMcpAgentIdentity
from umbod.core.connectors.downstream_mcp.catalog import StoreBackedDownstreamCapabilityCatalog
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt,
    DiscoveredToolWithoutOutputSchema,
    NoAuthConnectorDefinition,
    ToolCatalogSnapshot,
    ToolIdentity,
)
from umbod.core.connectors.downstream_mcp.stores import ReplaceToolCatalog, SaveConnectorDefinition
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.group_grants import AgentGrantTarget, GrantTarget
from umbod.core.permissions.composition import compose_connector_permission_catalog
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.ports import AssignablePermissionCatalog
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store

TOOL = ConnectorCapabilityRef("shared", "tool", "read")
PROMPT = ConnectorCapabilityRef("shared", "prompt", "read")
SHARED = NoAuthConnectorDefinition(
    connector_id="shared", display_name="Shared", endpoint_url="https://shared.example/mcp"
)


def target_for(identity: PublicMcpAgentIdentity) -> GrantTarget:
    return AgentGrantTarget(kind="agent", agent_id=identity.agent_id)


async def shared_catalog(database: Database) -> AssignablePermissionCatalog:
    stores = await create_downstream_mcp_stores_for_test("permissions-test-secret", database)
    await stores.definitions.save(SaveConnectorDefinition(definition=SHARED))
    await stores.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
        connector_id="shared",
        discovered_at=datetime.now(UTC),
        tools=(DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id="shared", downstream_name="read"),
            title="Read", description="Read", input_schema={"type": "object"},
        ),),
        prompts=(DiscoveredPrompt(name="read", title="Read", description="Read"),),
    )))
    publication = await create_connector_publishing_store(database)
    await publication.publish_connector("shared")
    activation = await create_capability_activation_store(database)
    for ref in (TOOL, PROMPT):
        await activation.set_status(
            CapabilityRef("downstream_mcp", "shared", ref.capability_kind, ref.capability_key),
            ActivationStatus.ENABLED,
        )
    return await permission_catalog(database)


async def permission_catalog(database: Database) -> AssignablePermissionCatalog:
    stores = await create_downstream_mcp_stores_for_test("permissions-test-secret", database)
    return compose_connector_permission_catalog(
        StoreBackedDownstreamCapabilityCatalog(stores.definitions, stores.catalogs),
        stores.definitions,
        await create_connector_publishing_store(database),
        await create_capability_activation_store(database),
        DatabaseManagedConnectorCatalogStore(database),
    )
