from typing import Literal, TypeVar
from uuid import UUID

from pydantic import TypeAdapter

from umbod.proxies import PydanticModel
from umbod.core.activation.stores.reads import EnabledToolReadScope, plan_enabled_tool_reads
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    ToolCatalogSnapshot,
    uses_personal_oauth,
)
from umbod.core.connectors.downstream_mcp.stores.reads import (
    plan_overview_catalog_reads,
    plan_overview_definition_read,
    plan_overview_health_reads,
)
from umbod.core.connectors.sdk.managed.catalog_reads import (
    plan_catalog_read, plan_managed_configurations, plan_managed_inventories, selected_catalog,
)
from umbod.core.connectors.sdk.managed.evidence import inventory_tool_names
from umbod.core.groups.stores.reads import plan_group_inventory_read
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import Database, TransactionMode
from umbod.core.persistence.plan import ManyRead, ReadPlan, ReadResults
from umbod.core.publishing.stores.reads import plan_publication_reads

from umbod.core.admin_overview.models import (
    Available, ConnectorCounts, OverviewBreakdown, OverviewSnapshot, ToolCounts,
)

RowT = TypeVar("RowT", bound=PydanticModel)
ToolKey = tuple[str, str, str]


class DatabaseOverviewReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read(self) -> OverviewSnapshot:
        inventory = ReadPlan()
        downstream_inventory = plan_overview_definition_read(inventory)
        managed_inventory = plan_catalog_read(inventory)
        groups = plan_group_inventory_read(inventory)
        async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
            initial = await inventory.execute(session)
            definition_adapter = TypeAdapter(ConnectorDefinition)
            shared_ids = tuple(
                row.connector_id
                for row in initial.get(downstream_inventory)
                if not uses_personal_oauth(definition_adapter.validate_python(row.document))
            )
            state = ReadPlan()
            selected = await selected_catalog(session, initial.get(managed_inventory))
            sdk = {key: sdk_permission_id(UUID(key)) for key in selected}
            managed_settings = plan_managed_configurations(state, tuple(selected))
            managed_catalogs = plan_managed_inventories(state, tuple(selected))
            catalogs = plan_overview_catalog_reads(state, shared_ids)
            health = plan_overview_health_reads(state, shared_ids)
            catalog_ids = tuple(sdk.values())
            identifiers = catalog_ids + shared_ids
            publications = plan_publication_reads(state, identifiers)
            activations = plan_enabled_tool_reads(state, (
                EnabledToolReadScope(connector_kind="sdk", connector_ids=catalog_ids),
                EnabledToolReadScope(connector_kind="downstream_mcp", connector_ids=shared_ids),
            ))
            results = await state.execute(session)
        published = frozenset(
            row.connector_id for row in _rows(results, publications) if row.published
        )
        previous = frozenset(
            row.connector_id for row in _rows(results, publications) if row.previously_published
        )
        enabled = frozenset(
            (row.connector_kind, row.connector_id, row.capability_key)
            for row in _rows(results, activations)
        )
        configured = frozenset(
            sdk[row.connector_id] for row in _rows(results, managed_settings)
        )
        managed_tools = frozenset(
            ("sdk", sdk[row.connector_id], name)
            for row in _rows(results, managed_catalogs)
            for name in inventory_tool_names(row.tool_keys)
        )
        downstream_tools = frozenset(
            ("downstream_mcp", row.connector_id, tool.identity.downstream_name)
            for row in _rows(results, catalogs)
            for tool in ToolCatalogSnapshot.model_validate(row.snapshot).tools
        )
        unhealthy = frozenset(
            row.connector_id for row in _rows(results, health)
            if row.document.get("status") == "unhealthy"
        )
        return OverviewSnapshot(
            breakdown=(
                _family("catalog", catalog_ids, configured, published, previous, frozenset(), managed_tools, enabled),
                _family(
                    "mcp", shared_ids, frozenset(shared_ids), published, previous,
                    unhealthy, downstream_tools, enabled,
                ),
            ),
            permission_groups=Available(
                status="available",
                value=sum(bool(row.group_id.strip()) for row in initial.get(groups)),
            ),
        )


def _rows(results: ReadResults, handles: tuple[ManyRead[RowT], ...]) -> tuple[RowT, ...]:
    return tuple(row for handle in handles for row in results.get(handle))


def _family(
    kind: Literal["catalog", "mcp"],
    connector_ids: tuple[str, ...],
    configured: frozenset[str],
    published: frozenset[str],
    previous: frozenset[str],
    unhealthy: frozenset[str],
    known_tools: frozenset[ToolKey],
    enabled_tools: frozenset[ToolKey],
) -> OverviewBreakdown:
    identifiers = frozenset(connector_ids)
    not_published = identifiers - published
    unpublished = not_published if kind == "mcp" else not_published & previous
    draft = frozenset() if kind == "mcp" else (not_published - previous) & configured
    unconfigured = frozenset() if kind == "mcp" else not_published - previous - configured
    return OverviewBreakdown(
        kind=kind,
        connectors=Available(
            status="available",
            value=ConnectorCounts(
                configured=len(identifiers) - len(unconfigured),
                published=len(identifiers & published),
                unconfigured=len(unconfigured),
                draft=len(draft),
                unpublished=len(unpublished),
                unhealthy=len(identifiers & unhealthy),
            ),
        ),
        tools=Available(
            status="available",
            value=ToolCounts(known=len(known_tools), enabled=len(known_tools & enabled_tools)),
        ),
    )
