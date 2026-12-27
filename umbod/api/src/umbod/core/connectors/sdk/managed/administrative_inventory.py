from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import batched
from typing import Literal
from uuid import UUID

from umbod.core.persistence import (
    AllFields, AllOf, Database, Equals, OneOf, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError, Query, ReadPlan, ReadSession, Unordered,
)

from ..installed.models import InstalledOrigin
from .catalog_models import ManagedAction, ManagedConnectorSummary
from .catalog_reads import plan_managed_inventories, read_summaries, require_selected
from .evidence import InventoryRecord, decode_inventory_record, interpret_authored_description, runtime_capabilities, snapshot_digest
from .icons import VerifiedSource, read_verified_sources
from .inventory_store import INVENTORY_ROWS
from .pinned_source import catalog_snapshot
from .ports import ManagedCatalogUnavailable
from .readiness_ports import BatchTargetReadiness
from .schema import (
    CAPABILITY_DESCRIPTION_CONNECTOR_ID, MANAGED_CAPABILITY_DESCRIPTION_TABLE, ManagedConnectorRow,
    MANAGED_READINESS_KEY_PROJECTION, MANAGED_READINESS_TABLE,
    READINESS_CONNECTOR_ID, READINESS_READY,
)
from .target_inventory import TargetInventory


@dataclass(frozen=True, slots=True)
class AdministrativeSummary:
    connector: ManagedConnectorSummary
    ready: bool
    available_actions: tuple[ManagedAction, ...]
    revision_enabled: bool
    icon_data_url: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ManagedAdministrativeInventory:
    database: Database
    targets: BatchTargetReadiness
    supported_deployment: Callable[[], bool]

    async def list_connectors(self) -> tuple[AdministrativeSummary, ...]:
        return await self._read("all")

    async def read_summary(self, connector_id: UUID) -> AdministrativeSummary:
        summary, = await self._read(connector_id)
        return summary

    async def _read(self, identifier: UUID | Literal["all"]) -> tuple[AdministrativeSummary, ...]:
        try:
            async with self.database.read_session() as session:
                catalog = await require_selected(session, identifier)
                summaries = await read_summaries(session, catalog)
                sources = await read_verified_sources(session, catalog)
                revisions: dict[str, str] = {}
                for batch in batched((row for row in catalog.rows if UUID(row.connector_id) in sources), 100):
                    revisions.update(await _supported_revisions(session, batch, sources))
                enabled = self.supported_deployment()
                configured = {
                    str(item.connector_id): revisions[str(item.connector_id)] for item in summaries
                    if enabled and item.configured and str(item.connector_id) in revisions
                }
                publishable = await self.targets.ready_connectors(session, configured)
                ready = await _checked_settings(session, publishable)
                return tuple(
                    _project(
                        item, supported=enabled and str(item.connector_id) in revisions,
                        publishable=str(item.connector_id) in publishable, ready=str(item.connector_id) in ready,
                        verified=item.connector_id in sources,
                        icon=sources[item.connector_id].icon_data_url if item.connector_id in sources else "",
                    )
                    for item in summaries
                )
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            raise ManagedCatalogUnavailable() from None


def _project(
    item: ManagedConnectorSummary, *, supported: bool, publishable: bool, ready: bool, verified: bool, icon: str,
) -> AdministrativeSummary:
    actions: list[ManagedAction] = []
    if supported:
        actions.append("configure")
    if item.status == "published":
        actions.append("unpublish")
    elif publishable:
        actions.append("publish")
    revision_enabled = verified and isinstance(item.origin, InstalledOrigin) and item.origin.selected
    return AdministrativeSummary(item, ready, tuple(actions), revision_enabled, icon)


async def _checked_settings(session: ReadSession, identifiers: frozenset[str]) -> frozenset[str]:
    plan = ReadPlan()
    handles = tuple(
        plan.find_many(MANAGED_READINESS_TABLE, Query(
            AllOf((OneOf(READINESS_CONNECTOR_ID, batch), Equals(READINESS_READY, True))),
            MANAGED_READINESS_KEY_PROJECTION, Unordered(),
        ))
        for batch in batched(sorted(identifiers), 200)
    )
    results = await plan.execute(session)
    return frozenset(row.connector_id for handle in handles for row in results.get(handle))


async def _supported_revisions(
    session: ReadSession, connectors: tuple[ManagedConnectorRow, ...], sources: dict[UUID, VerifiedSource],
) -> dict[str, str]:
    ids = tuple(row.connector_id for row in connectors)
    plan = ReadPlan()
    inventories = plan_managed_inventories(plan, ids)
    descriptions = plan.find_many(
        MANAGED_CAPABILITY_DESCRIPTION_TABLE, Query(OneOf(CAPABILITY_DESCRIPTION_CONNECTOR_ID, ids), AllFields(), Unordered()),
    )
    groups = tuple(
        (rows.key, plan.find_many(rows.table, Query(OneOf(rows.connector, ids), AllFields(), Unordered())))
        for rows in INVENTORY_ROWS
    )
    results = await plan.execute(session)
    records = {
        row.connector_id: decode_inventory_record(row.tool_keys)
        for handle in inventories for row in results.get(handle)
    }
    authored = {row.connector_id: interpret_authored_description(row.description) for row in results.get(descriptions)}
    targets: dict[tuple[str, str, str], dict[str, str]] = defaultdict(dict)
    for key, handle in groups:
        for target in results.get(handle):
            targets[target.connector_id, target.revision_id, key.kind][target.target_id] = target.description
    supported: dict[str, str] = {}
    for managed in connectors:
        identifier = managed.connector_id
        pin = sources[UUID(identifier)].pin
        revision = str(pin.revision.revision_id)
        record = records.get(identifier)
        description = authored.get(identifier)
        if not isinstance(record, InventoryRecord) or description is None:
            continue
        inventory = record.inventory()
        try:
            declarations = TargetInventory(tuple(
                inventory.restore(key, targets[identifier, revision, key.kind]) for key, _ in groups
            ))
        except ValueError:
            continue
        snapshot = catalog_snapshot(managed, record, description, declarations)
        if snapshot_digest(snapshot, pin) == record.snapshot_sha256 and runtime_capabilities(inventory):
            supported[identifier] = revision
    return supported
