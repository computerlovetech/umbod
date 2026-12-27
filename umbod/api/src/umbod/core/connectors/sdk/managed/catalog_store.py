from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from uuid import UUID

from umbod.core.persistence import (
    Database,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadPlan,
    ReadSession,
    Unordered,
)

from ..installed.queries import managed_draft_ids
from .catalog_reads import SelectedCatalog, plan_managed_inventories, read_selected, read_summaries, require_selected
from .icons import read_managed_icons
from .catalog_models import (
    ManagedConnectorConfiguration,
    ManagedConnectorSummary,
    ManagedPermissionTarget,
    ManagedInventory,
    ManagedInventoryAvailable,
)
from .configuration_evidence import find_configuration_evidence, read_configuration_evidence, selected_origin
from .evidence import interpret_inventory, read_inventory
from .pinned_source import (
    PinnedSdkSourceUnavailable,
    find_managed_connector,
    require_pinned_read,
    read_effective_pin_metadata,
)
from .ports import (
    ManagedCatalogUnavailable,
    ManagedConnectorNotFound,
)
from .target_readiness import TargetReadiness, TargetReport
from .schema import (
    CONNECTOR_ID,
    MANAGED_CATALOG_DRAFT_PROJECTION,
    MANAGED_CONNECTOR_TABLE,
    ManagedCatalogRow,
    ManagedConnectorRow,
)


class KeepSettings(Enum):
    UNCHANGED = auto()


class _MissingConnectorRow(Enum):
    NOT_FOUND = auto()


class _InvalidManagedCatalogRow(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ConfigurationSnapshot:
    settings: ManagedConnectorConfiguration
    targets: TargetReport
    published: bool
    connection_test: bool


@dataclass(frozen=True, slots=True)
class ManagedPermissionInventory:
    targets: Mapping[UUID, ManagedPermissionTarget]
    icons: Mapping[UUID, str] = field(repr=False)

    async def list_permission_targets(self) -> tuple[ManagedPermissionTarget, ...]:
        return tuple(self.targets.values())

    async def read_permission_target(self, connector_id: UUID) -> ManagedPermissionTarget:
        if connector_id not in self.targets:
            raise ManagedConnectorNotFound()
        return self.targets[connector_id]


async def _permission_targets(session: ReadSession, catalog: SelectedCatalog) -> dict[UUID, ManagedPermissionTarget]:
    plan = ReadPlan()
    handles = plan_managed_inventories(plan, tuple(catalog.origins))
    results = await plan.execute(session)
    capabilities = {
        row.connector_id: inventory.capabilities
        for handle in handles for row in results.get(handle)
        if isinstance(inventory := interpret_inventory(row.tool_keys), ManagedInventoryAvailable)
    }
    return {
        UUID(row.connector_id): ManagedPermissionTarget(UUID(row.connector_id), row.display_name, capabilities[row.connector_id])
        for row in catalog.rows if row.connector_id in capabilities
    }


class DatabaseManagedConnectorCatalogStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def list_connectors(self) -> tuple[ManagedConnectorSummary, ...]:
        try:
            async with self._database.read_session() as session:
                return await read_summaries(session, await read_selected(session, "all"))
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None

    async def read_summary(self, connector_id: UUID) -> ManagedConnectorSummary:
        try:
            async with self._database.read_session() as session:
                summary, = await read_summaries(session, await require_selected(session, connector_id))
                return summary
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None

    async def list_permission_targets(self) -> tuple[ManagedPermissionTarget, ...]:
        try:
            async with self._database.read_session() as session:
                selected = await read_selected(session, "all")
                targets = await _permission_targets(session, selected)
                return tuple(targets.values())
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            raise ManagedCatalogUnavailable() from None

    async def permission_inventory(self) -> ManagedPermissionInventory:
        try:
            async with self._database.read_session() as session:
                selected = await read_selected(session, "all")
                targets = await _permission_targets(session, selected)
                icons = await read_managed_icons(session, selected)
                return ManagedPermissionInventory(targets, icons)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None

    async def read_permission_target(self, connector_id: UUID) -> ManagedPermissionTarget:
        result = await self._read_inventory(connector_id)
        if isinstance(result, _MissingConnectorRow):
            raise ManagedConnectorNotFound()
        connector, inventory = result
        if isinstance(inventory, ManagedInventoryAvailable):
            return ManagedPermissionTarget(connector_id, connector.display_name, inventory.capabilities)
        raise ManagedConnectorNotFound()

    async def read_inventory(self, connector_id: UUID) -> ManagedInventory:
        result = await self._read_inventory(connector_id)
        if isinstance(result, _MissingConnectorRow):
            raise ManagedConnectorNotFound()
        _, inventory = result
        return inventory

    async def _read_inventory(
        self, connector_id: UUID,
    ) -> tuple[ManagedCatalogRow, ManagedInventory] | _MissingConnectorRow:
        try:
            async with self._database.read_session() as session:
                connector = await session.find_one(
                    MANAGED_CONNECTOR_TABLE, Query(Equals(CONNECTOR_ID, str(connector_id)), MANAGED_CATALOG_DRAFT_PROJECTION, Unordered()),
                )
                if connector is None:
                    return _MissingConnectorRow.NOT_FOUND
                _catalog_connector_id(connector.connector_id, connector.status)
                _catalog_uuid(connector.draft_id, "Invalid managed draft identifier")
                if not await managed_draft_ids(session, (connector.draft_id,)):
                    return _MissingConnectorRow.NOT_FOUND
                return connector, await read_inventory(session, connector.connector_id)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None

    async def require_connector(self, connector_id: UUID) -> None:
        try:
            async with self._database.read_session() as session:
                connector = await find_managed_connector(session, connector_id)
                if isinstance(connector, ManagedConnectorRow):
                    _catalog_connector_id(connector.connector_id, connector.status)
                    await selected_origin(session, connector_id)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None
        if not isinstance(connector, ManagedConnectorRow):
            raise ManagedConnectorNotFound()

    async def read_configuration(
        self, connector_id: UUID
    ) -> ManagedConnectorConfiguration:
        try:
            async with self._database.read_session() as session:
                result = await find_configuration_evidence(session, connector_id)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            raise ManagedCatalogUnavailable() from None
        return require_pinned_read(result).current

    async def read_active_revision_id(self, connector_id: UUID) -> UUID:
        result = await self._read_active_revision_id(connector_id)
        if isinstance(result, _MissingConnectorRow):
            raise ManagedConnectorNotFound()
        return result

    async def _read_active_revision_id(self, connector_id: UUID) -> UUID | _MissingConnectorRow:
        try:
            async with self._database.read_session() as session:
                managed = await find_managed_connector(session, connector_id)
                if not isinstance(managed, ManagedConnectorRow):
                    return _MissingConnectorRow.NOT_FOUND
                _catalog_connector_id(managed.connector_id, managed.status)
                _catalog_uuid(managed.draft_id, "Invalid managed draft identifier")
                pin = await read_effective_pin_metadata(session, managed)
                return pin.revision.revision_id
        except (
            PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
            _InvalidManagedCatalogRow, PinnedSdkSourceUnavailable,
        ):
            raise ManagedCatalogUnavailable() from None

    async def read_with_targets(self, connector_id: UUID, targets: TargetReadiness) -> ConfigurationSnapshot:
        try:
            async with self._database.read_session() as session:
                evidence = await read_configuration_evidence(session, connector_id)
                report = await targets.assess(session, connector_id)
                revision = evidence.scope.pin.revision.revision_id
                if report.snapshots.keys() != {group.key.kind for group in evidence.scope.targets.groups}:
                    raise ManagedCatalogUnavailable()
                if any(snapshot.active_revision_id != revision for snapshot in report.snapshots.values()):
                    raise ManagedCatalogUnavailable()
                return ConfigurationSnapshot(
                    evidence.current, report, evidence.published, evidence.connection_test and report.support == "supported",
                )
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, PinnedSdkSourceUnavailable):
            raise ManagedCatalogUnavailable() from None


def _catalog_uuid(value: str, message: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as error:
        raise _InvalidManagedCatalogRow(message) from error


def _catalog_connector_id(connector_id: str, status: str) -> UUID:
    if status != "inactive":
        raise _InvalidManagedCatalogRow("Invalid managed connector state")
    return _catalog_uuid(connector_id, "Invalid managed connector identifier")
