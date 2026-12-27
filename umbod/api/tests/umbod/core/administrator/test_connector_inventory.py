from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from umbod.core.administrator.models import SdkReference
from umbod.core.connectors.sdk.installed.models import McpOrigin
from umbod.core.connectors.sdk.managed.catalog_models import ManagedConnectorSummary
from umbod.core.connectors.sdk.managed.administrative_inventory import AdministrativeSummary, ManagedAdministrativeInventory

from umbod.core.administrator.connector_configuration.models import ConnectorReference
from umbod.core.administrator import ConnectorInventory, ConnectorInventoryEntry
from umbod.core.administrator.connectors.inventory import CatalogConnectorInventory, ManagedInventoryEntry
from umbod.core.connectors.downstream_mcp.catalog.definitions import InMemoryConnectorDefinitionReader
from umbod.core.connectors.downstream_mcp.models import (
    OAuthConnectorDefinition,
    StaticBearerConnectorDefinition,
)
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionList
from umbod.core.publishing.stores.reads import PublicationReadState
from umbod.core.publishing.stores.schema import PublicationStateRecord


@pytest.mark.asyncio
async def test_inventory_projects_all_connector_kinds_in_kind_and_id_order() -> None:
    sdk = AsyncMock(spec=ManagedAdministrativeInventory)
    identifier = UUID("5f05abe5-5399-4bab-88ae-f36ddc822209")
    sdk.list_connectors.return_value = (AdministrativeSummary(
        ManagedConnectorSummary(identifier, "Monitor", "Status", "published", True, McpOrigin.MCP),
        False, ("configure", "unpublish"), False, "data:image/svg+xml;base64,private",
    ),)
    inventory: ConnectorInventory = CatalogConnectorInventory(
        sdk=sdk,
        downstream_reader=InMemoryConnectorDefinitionReader(
            ConnectorDefinitionList(
                definitions=(
                    StaticBearerConnectorDefinition(
                        connector_id="shared-a",
                        display_name="Shared Example",
                        tool_name_prefix="shared_example",
                        capability_description="Access shared capabilities.",
                        endpoint_url="https://shared.example.test/mcp",
                        public_path="/mcp/proxies/shared-a",
                        header_type="custom",
                        custom_header_name="X-Access-Token",
                    ),
                    OAuthConnectorDefinition(
                        connector_id="personal-z",
                        display_name="Personal Example",
                        tool_name_prefix="personal_example",
                        capability_description="Access personal capabilities.",
                        endpoint_url="https://personal.example.test/mcp",
                        public_path="/mcp/proxies/personal-z",
                        authorization_mode="personal",
                    ),
                )
            )
        ),
        publication_reader=PublicationReadState(
            (
                PublicationStateRecord(
                    connector_id=f"sdk:{identifier}", published=True, previously_published=True,
                    revision=1, updated_at="2026-01-01T00:00:00Z",
                ),
                PublicationStateRecord(
                    connector_id="personal-z",
                    published=True,
                    previously_published=True,
                    revision=1,
                    updated_at="2026-01-01T00:00:00Z",
                ),
                PublicationStateRecord(
                    connector_id="orphaned-publication",
                    published=True,
                    previously_published=True,
                    revision=2,
                    updated_at="2026-01-01T00:00:00Z",
                ),
            )
        ),
    )

    assert await inventory.list_connectors() == (
        ConnectorInventoryEntry(
            connector=ConnectorReference(connector_kind="downstream_mcp", connector_id="personal-z"),
            display_name="Personal Example",
            publication_state="published",
            authorization_mode="personal",
        ),
        ConnectorInventoryEntry(
            connector=ConnectorReference(connector_kind="downstream_mcp", connector_id="shared-a"),
            display_name="Shared Example",
            publication_state="unpublished",
            authorization_mode="shared",
        ),
        ManagedInventoryEntry(
            status="published", configured=True, ready=False, available_actions=("configure", "unpublish"),
            connector=SdkReference(connector_kind="sdk", connector_id=f"sdk:{identifier}"),
            display_name="Monitor", publication_state="published", authorization_mode="shared",
        ),
    )


@pytest.mark.asyncio
async def test_inventory_returns_empty_tuple_when_no_connectors_are_registered() -> None:
    inventory: ConnectorInventory = CatalogConnectorInventory(
        sdk=AsyncMock(spec=ManagedAdministrativeInventory, list_connectors=AsyncMock(return_value=())),
        downstream_reader=InMemoryConnectorDefinitionReader(ConnectorDefinitionList(definitions=())),
        publication_reader=PublicationReadState(()),
    )

    assert await inventory.list_connectors() == ()
