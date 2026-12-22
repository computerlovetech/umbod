from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from enum import Enum, auto
from uuid import UUID

from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    Equals,
    NoFilter,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
)

from ..drafts.queries import shared_draft_ids
from .catalog import check_configuration
from .catalog_models import (
    CheckedSettings,
    ManagedConnectorConfiguration,
    ManagedConnectorSummary,
    ManagedPermissionTarget,
    ManagedPermissionTool,
    ManagedToolInventory,
    ManagedToolInventoryAvailable,
    ManagedToolInventoryUnavailable,
    SavedConfiguration,
    StaleConfiguration,
    UnsavedConfiguration,
)
from .configuration_schema import UnsupportedManagedConfiguration, pinned_configuration_fields
from .evidence import interpret_tool_inventory, read_tool_inventory
from .pinned_source import (
    PinnedPortableSourceUnavailable,
    PinnedTargets,
    find_managed_connector,
    find_pinned_targets,
    require_pinned_read,
    read_effective_pin_metadata,
)
from .ports import (
    ManagedCatalogUnavailable,
    ManagedConfigurationWriteUnconfirmed,
    ManagedConnectorNotFound,
)
from .readiness_store import configuration_generation, install_configuration
from .target_binding_store import PreparedBindingChange
from .target_readiness import TargetReadiness, TargetReport
from .schema import (
    ACTIVE_REVISION_CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    ManagedCatalogDetailRow,
    CONFIGURATION_CONNECTOR_ID,
    CONNECTOR_ID,
    MANAGED_CATALOG_DETAIL_PROJECTION,
    MANAGED_CATALOG_DRAFT_PROJECTION,
    MANAGED_CATALOG_PROJECTION,
    MANAGED_CONFIGURATION_KEY_PROJECTION,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_TOOL_CATALOG_TABLE,
    ManagedCatalogRow,
    ManagedConnectorRow,
)


class KeepSettings(Enum):
    UNCHANGED = auto()


class _MissingConnectorRow(Enum):
    NOT_FOUND = auto()


class _InvalidManagedCatalogRow(ValueError):
    pass


async def _configuration_pin(session: ReadSession, connector: ManagedCatalogDetailRow) -> str:
    active = await session.find_one(MANAGED_ACTIVE_REVISION_TABLE, Query(
        Equals(ACTIVE_REVISION_CONNECTOR_ID, connector.connector_id), AllFields(), Unordered(),
    ))
    return active.revision_id if active else connector.revision_id


def _permission_tools(inventory: ManagedToolInventoryAvailable) -> tuple[ManagedPermissionTool, ...]:
    return tuple(ManagedPermissionTool(tool.operation_name, tool.description) for tool in inventory.tools)


@dataclass(frozen=True, slots=True)
class ConfigurationSnapshot:
    settings: ManagedConnectorConfiguration
    targets: TargetReport


async def _snapshot(
    session: ReadSession, settings: ManagedConnectorConfiguration, targets: TargetReadiness,
) -> ConfigurationSnapshot:
    report = await targets.assess(session, settings.connector.connector_id)
    if any(str(snapshot.active_revision_id) != settings.active_revision_id for snapshot in report.snapshots.values()):
        raise ManagedCatalogUnavailable()
    return ConfigurationSnapshot(settings, report)


class DatabaseManagedConnectorCatalogStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def list_connectors(self) -> tuple[ManagedConnectorSummary, ...]:
        try:
            async with self._database.read_session() as session:
                rows = await session.find_many(
                    MANAGED_CONNECTOR_TABLE,
                    Query(NoFilter(), MANAGED_CATALOG_PROJECTION, Unordered()),
                )
                configured = await session.find_many(
                    MANAGED_CONFIGURATION_TABLE,
                    Query(
                        NoFilter(), MANAGED_CONFIGURATION_KEY_PROJECTION, Unordered()
                    ),
                )
                configured_ids = {record.connector_id for record in configured}
                return tuple(
                    _summary(row, row.connector_id in configured_ids)
                    for row in sorted(
                        rows,
                        key=lambda row: (row.display_name.casefold(), row.connector_id),
                    )
                )
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None

    async def read_summary(self, connector_id: UUID) -> ManagedConnectorSummary:
        try:
            async with self._database.read_session() as session:
                row = await session.find_one(
                    MANAGED_CONNECTOR_TABLE,
                    Query(Equals(CONNECTOR_ID, str(connector_id)), MANAGED_CATALOG_PROJECTION, Unordered()),
                )
                if row is None:
                    raise ManagedConnectorNotFound()
                configured = await session.find_one(
                    MANAGED_CONFIGURATION_TABLE,
                    Query(Equals(CONFIGURATION_CONNECTOR_ID, str(connector_id)), MANAGED_CONFIGURATION_KEY_PROJECTION, Unordered()),
                )
                return _summary(row, configured is not None)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None

    async def list_permission_targets(self) -> tuple[ManagedPermissionTarget, ...]:
        try:
            async with self._database.read_session() as session:
                connectors = await session.find_many(
                    MANAGED_CONNECTOR_TABLE, Query(NoFilter(), MANAGED_CATALOG_DRAFT_PROJECTION, Unordered()),
                )
                draft_ids = tuple(sorted({row.draft_id for row in connectors}))
                for draft_id in draft_ids:
                    _catalog_uuid(draft_id, "Invalid managed draft identifier")
                shared = await shared_draft_ids(session, draft_ids)
                if not shared:
                    return ()
                catalogs = await session.find_many(
                    MANAGED_TOOL_CATALOG_TABLE, Query(NoFilter(), AllFields(), Unordered()),
                )
            tools_by_id = {
                catalog.connector_id: _permission_tools(inventory)
                for catalog in catalogs
                if isinstance(inventory := interpret_tool_inventory(catalog.tool_keys), ManagedToolInventoryAvailable)
            }
            return tuple(
                ManagedPermissionTarget(
                    _catalog_connector_id(connector.connector_id, connector.status),
                    connector.display_name,
                    tools_by_id[connector.connector_id],
                )
                for connector in connectors
                if connector.draft_id in shared and connector.connector_id in tools_by_id
            )
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None

    async def read_permission_target(self, connector_id: UUID) -> ManagedPermissionTarget:
        result = await self._read_tool_inventory(connector_id)
        if isinstance(result, _MissingConnectorRow):
            raise ManagedConnectorNotFound()
        connector, inventory = result
        if isinstance(inventory, ManagedToolInventoryAvailable):
            return ManagedPermissionTarget(connector_id, connector.display_name, _permission_tools(inventory))
        raise ManagedConnectorNotFound()

    async def read_tool_inventory(self, connector_id: UUID) -> ManagedToolInventory:
        result = await self._read_tool_inventory(connector_id)
        if isinstance(result, _MissingConnectorRow):
            raise ManagedConnectorNotFound()
        _, inventory = result
        return inventory

    async def _read_tool_inventory(
        self, connector_id: UUID,
    ) -> tuple[ManagedCatalogRow, ManagedToolInventory] | _MissingConnectorRow:
        try:
            async with self._database.read_session() as session:
                connector = await session.find_one(
                    MANAGED_CONNECTOR_TABLE, Query(Equals(CONNECTOR_ID, str(connector_id)), MANAGED_CATALOG_DRAFT_PROJECTION, Unordered()),
                )
                if connector is None:
                    return _MissingConnectorRow.NOT_FOUND
                _catalog_connector_id(connector.connector_id, connector.status)
                _catalog_uuid(connector.draft_id, "Invalid managed draft identifier")
                if not await shared_draft_ids(session, (connector.draft_id,)):
                    return connector, ManagedToolInventoryUnavailable.NOT_SAVED
                return connector, await read_tool_inventory(session, connector.connector_id)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None

    async def require_connector(self, connector_id: UUID) -> None:
        try:
            async with self._database.read_session() as session:
                connector = await find_managed_connector(session, connector_id)
                if isinstance(connector, ManagedConnectorRow):
                    _catalog_connector_id(connector.connector_id, connector.status)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidManagedCatalogRow):
            raise ManagedCatalogUnavailable() from None
        if not isinstance(connector, ManagedConnectorRow):
            raise ManagedConnectorNotFound()

    async def read_configuration(
        self, connector_id: UUID
    ) -> ManagedConnectorConfiguration:
        result = await self._read_configuration(connector_id)
        if isinstance(result, _MissingConnectorRow):
            raise ManagedConnectorNotFound()
        return result

    async def _read_configuration(
        self, connector_id: UUID,
    ) -> ManagedConnectorConfiguration | _MissingConnectorRow:
        try:
            async with self._database.read_session() as session:
                return await _current_configuration(session, connector_id)
        except (
            PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
            _InvalidManagedCatalogRow, UnsupportedManagedConfiguration,
        ):
            raise ManagedCatalogUnavailable() from None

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
            _InvalidManagedCatalogRow, PinnedPortableSourceUnavailable,
        ):
            raise ManagedCatalogUnavailable() from None

    async def read_with_targets(self, connector_id: UUID, targets: TargetReadiness) -> ConfigurationSnapshot:
        try:
            async with self._database.read_session() as session:
                settings = await _current_configuration(session, connector_id)
                if isinstance(settings, _MissingConnectorRow):
                    raise ManagedConnectorNotFound()
                return await _snapshot(session, settings, targets)
        except (
            PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, PinnedPortableSourceUnavailable,
            _InvalidManagedCatalogRow, UnsupportedManagedConfiguration,
        ):
            raise ManagedCatalogUnavailable() from None

    @asynccontextmanager
    async def configuration_read(self) -> AsyncIterator[ReadSession]:
        try:
            async with self._database.read_session() as session:
                yield session
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, PinnedPortableSourceUnavailable):
            raise ManagedCatalogUnavailable() from None

    async def replace_with_targets(
        self, connector_id: UUID, values: CheckedSettings | KeepSettings, *, expected_revision: str,
        expected_active_revision_id: UUID, changes: tuple[PreparedBindingChange, ...], targets: TargetReadiness,
    ) -> ConfigurationSnapshot:
        require_ordinary_changes(changes)
        async with self._configuration_transaction() as session:
            current, scope = await configuration_scope(session, connector_id, expected_revision, expected_active_revision_id)
            await require_binding_changes(session, connector_id, scope, changes)
            current = await write_configuration(session, current, values, changes)
            return await _snapshot(session, current, targets)

    @asynccontextmanager
    async def _configuration_transaction(self) -> AsyncIterator[DatabaseSession]:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                yield session
        except PinnedPortableSourceUnavailable:
            raise ManagedCatalogUnavailable() from None
        except (
            PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
            ManagedCatalogUnavailable,
        ):
            raise ManagedConfigurationWriteUnconfirmed() from None


async def _current_configuration(
    session: ReadSession, connector_id: UUID,
) -> ManagedConnectorConfiguration | _MissingConnectorRow:
    connector = await session.find_one(MANAGED_CONNECTOR_TABLE, Query(
        Equals(CONNECTOR_ID, str(connector_id)), MANAGED_CATALOG_DETAIL_PROJECTION, Unordered(),
    ))
    if connector is None:
        return _MissingConnectorRow.NOT_FOUND
    fields = pinned_configuration_fields(connector.configuration_schema_json)
    pin = await _configuration_pin(session, connector)
    generation = await configuration_generation(session, connector_id)
    row = await session.find_one(MANAGED_CONFIGURATION_TABLE, Query(
        Equals(CONFIGURATION_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered(),
    ))
    if row is None:
        return ManagedConnectorConfiguration(_summary(connector, False), fields, UnsavedConfiguration.NOT_SAVED, pin, generation)
    saved = check_configuration(fields, row.configuration.root)
    if not isinstance(saved, SavedConfiguration):
        raise _InvalidManagedCatalogRow("Invalid saved managed configuration")
    return ManagedConnectorConfiguration(_summary(connector, True), fields, saved, pin, generation)


def require_ordinary_changes(changes: tuple[PreparedBindingChange, ...]) -> None:
    if any(change.removes for change in changes):
        raise TypeError("Binding removal requires review")


async def configuration_scope(
    session: ReadSession, connector_id: UUID, expected_revision: str, expected_active_revision_id: UUID,
) -> tuple[ManagedConnectorConfiguration, PinnedTargets]:
    try:
        current = await _current_configuration(session, connector_id)
    except (_InvalidManagedCatalogRow, UnsupportedManagedConfiguration):
        raise ManagedCatalogUnavailable() from None
    if isinstance(current, _MissingConnectorRow):
        raise ManagedConnectorNotFound()
    if current.revision != expected_revision or current.active_revision_id != str(expected_active_revision_id):
        raise StaleConfiguration()
    scope = require_pinned_read(await find_pinned_targets(session, connector_id))
    if scope.pin.revision.revision_id != expected_active_revision_id:
        raise StaleConfiguration()
    return current, scope


async def require_binding_changes(
    session: ReadSession, connector_id: UUID, scope: PinnedTargets, changes: tuple[PreparedBindingChange, ...],
) -> None:
    for change in changes:
        await change.require(session, connector_id, scope)


async def write_configuration(
    session: DatabaseSession, current: ManagedConnectorConfiguration,
    values: CheckedSettings | KeepSettings, changes: tuple[PreparedBindingChange, ...],
) -> ManagedConnectorConfiguration:
    if isinstance(values, CheckedSettings):
        if values.connector_id != current.connector.connector_id or str(values.revision_id) != current.active_revision_id:
            raise StaleConfiguration()
        current = await _replace_settings(session, current, values)
    elif values is not KeepSettings.UNCHANGED:
        raise TypeError("Expected checked settings")
    for change in changes:
        await change.write(session)
    return current


async def _replace_settings(
    session: DatabaseSession, current: ManagedConnectorConfiguration, checked: CheckedSettings,
) -> ManagedConnectorConfiguration:
    configuration = SavedConfiguration(dict(checked.values))
    if configuration == current.configuration:
        return current
    generation = await install_configuration(session, checked)
    return replace(current, connector=replace(current.connector, configured=True), configuration=configuration, generation=generation)


def _catalog_uuid(value: str, message: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as error:
        raise _InvalidManagedCatalogRow(message) from error


def _catalog_connector_id(connector_id: str, status: str) -> UUID:
    if status != "inactive":
        raise _InvalidManagedCatalogRow("Invalid managed connector state")
    return _catalog_uuid(connector_id, "Invalid managed connector identifier")


def _summary(row: ManagedCatalogRow, configured: bool) -> ManagedConnectorSummary:
    return ManagedConnectorSummary(
        _catalog_connector_id(row.connector_id, row.status),
        row.display_name,
        row.description,
        "inactive",
        configured,
    )
