from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import batched
from typing import Literal
from uuid import UUID

from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import AllFields, NoFilter, OneOf, Query, ReadPlan, ReadSession, Unordered
from umbod.core.persistence.plan import ManyRead, ReadPlanOperations
from umbod.core.publishing.stores.reads import plan_publication_reads

from ..installed.models import SourceOrigin
from ..installed.queries import catalog_origins
from .catalog_models import ManagedConnectorSummary, managed_status
from .configuration_evidence import selected_origin
from .pinned_source import read_managed_connector
from .ports import ManagedCatalogUnavailable
from .schema import (
    CONFIGURATION_CONNECTOR_ID, CONNECTOR_ID, MANAGED_CATALOG_DRAFT_PROJECTION,
    MANAGED_CONFIGURATION_KEY_PROJECTION, MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE, MANAGED_INVENTORY_CONNECTOR_ID, MANAGED_INVENTORY_TABLE,
    ManagedCatalogDraftRow, ManagedConfigurationKey, ManagedConnectorRow, ManagedInventoryRow,
)


def plan_catalog_read(plan: ReadPlanOperations) -> ManyRead[ManagedCatalogDraftRow]:
    return plan.find_many(
        MANAGED_CONNECTOR_TABLE, Query(NoFilter(), MANAGED_CATALOG_DRAFT_PROJECTION, Unordered()),
    )


def _validate_row(row: ManagedCatalogDraftRow | ManagedConnectorRow) -> None:
    try:
        if row.status != "inactive" or str(UUID(row.connector_id)) != row.connector_id or str(UUID(row.draft_id)) != row.draft_id:
            raise ManagedCatalogUnavailable()
    except ValueError:
        raise ManagedCatalogUnavailable() from None


async def selected_catalog(
    session: ReadSession, rows: Sequence[ManagedCatalogDraftRow | ManagedConnectorRow],
) -> dict[str, SourceOrigin]:
    for row in rows:
        _validate_row(row)
    origins = await catalog_origins(session, {row.draft_id: row.connector_id for row in rows})
    return {row.connector_id: origins[row.draft_id] for row in rows if row.draft_id in origins}


def plan_managed_configurations(
    plan: ReadPlanOperations, identifiers: tuple[str, ...],
) -> tuple[ManyRead[ManagedConfigurationKey], ...]:
    return tuple(
        plan.find_many(
            MANAGED_CONFIGURATION_TABLE, Query(OneOf(CONFIGURATION_CONNECTOR_ID, batch), MANAGED_CONFIGURATION_KEY_PROJECTION, Unordered()),
        )
        for batch in batched(identifiers, 200)
    )


def plan_managed_inventories(
    plan: ReadPlanOperations, identifiers: tuple[str, ...],
) -> tuple[ManyRead[ManagedInventoryRow], ...]:
    return tuple(
        plan.find_many(
            MANAGED_INVENTORY_TABLE, Query(OneOf(MANAGED_INVENTORY_CONNECTOR_ID, batch), AllFields(), Unordered()),
        )
        for batch in batched(identifiers, 200)
    )


@dataclass(frozen=True, slots=True)
class SelectedCatalog:
    rows: tuple[ManagedConnectorRow, ...]
    origins: Mapping[str, SourceOrigin]


async def read_selected(session: ReadSession, identifiers: tuple[UUID, ...] | Literal["all"]) -> SelectedCatalog:
    predicate = NoFilter() if identifiers == "all" else OneOf(CONNECTOR_ID, tuple(map(str, identifiers)))
    rows = await session.find_many(MANAGED_CONNECTOR_TABLE, Query(predicate, AllFields(), Unordered()))
    selected = await selected_catalog(session, rows)
    return SelectedCatalog(tuple(row for row in rows if row.connector_id in selected), selected)


async def require_selected(session: ReadSession, identifier: UUID | Literal["all"]) -> SelectedCatalog:
    if identifier == "all":
        return await read_selected(session, "all")
    row = await read_managed_connector(session, identifier)
    _validate_row(row)
    origin = await selected_origin(session, identifier)
    return SelectedCatalog((row,), {row.connector_id: origin})


async def read_summaries(session: ReadSession, catalog: SelectedCatalog) -> tuple[ManagedConnectorSummary, ...]:
    selected = catalog.origins
    state = ReadPlan()
    configurations = plan_managed_configurations(state, tuple(selected))
    ids = {key: sdk_permission_id(UUID(key)) for key in selected}
    publications = plan_publication_reads(state, tuple(ids.values()))
    results = await state.execute(session)
    configured = {row.connector_id for read in configurations for row in results.get(read)}
    published = {row.connector_id for read in publications for row in results.get(read) if row.published}
    previous = {row.connector_id for read in publications for row in results.get(read) if row.previously_published}
    return tuple(
        ManagedConnectorSummary(
            UUID(row.connector_id), row.display_name, row.description,
            managed_status(
                configured=row.connector_id in configured, published=ids[row.connector_id] in published,
                previously_published=ids[row.connector_id] in previous,
            ),
            row.connector_id in configured, selected[row.connector_id],
        )
        for row in sorted(catalog.rows, key=lambda item: (item.display_name.casefold(), item.connector_id))
    )
