from collections.abc import Mapping
from enum import Enum, auto
from uuid import UUID

from umbod.core.persistence import (
    AllFields,
    Database,
    Equals,
    NoFilter,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

from ..drafts.queries import shared_draft_ids
from .catalog import check_configuration
from .catalog_models import (
    ConfigurationReplacementResult,
    ManagedConnectorConfiguration,
    ManagedConnectorSummary,
    ManagedPermissionTarget,
    ManagedPermissionTool,
    ManagedToolInventory,
    ManagedToolInventoryAvailable,
    ManagedToolInventoryUnavailable,
    SavedConfiguration,
    UnsavedConfiguration,
)
from .configuration_schema import UnsupportedManagedConfiguration, pinned_configuration_fields
from .evidence import interpret_tool_inventory, read_tool_inventory
from .pinned_source import (
    PinnedPortableSourceUnavailable,
    find_managed_connector,
    read_effective_pin_metadata,
)
from .ports import (
    ManagedCatalogUnavailable,
    ManagedConfigurationWriteUnconfirmed,
    ManagedConnectorNotFound,
)
from .readiness_store import replace_configuration_generation
from .schema import (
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
    ManagedConfigurationKey,
    ManagedConfigurationRow,
    ManagedConnectorRow,
    ManagedValues,
)


class _MissingConnectorRow(Enum):
    NOT_FOUND = auto()


class _InvalidManagedCatalogRow(ValueError):
    pass


def _permission_tools(inventory: ManagedToolInventoryAvailable) -> tuple[ManagedPermissionTool, ...]:
    return tuple(ManagedPermissionTool(tool.operation_name, tool.description) for tool in inventory.tools)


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
                connector = await session.find_one(
                    MANAGED_CONNECTOR_TABLE,
                    Query(
                        Equals(CONNECTOR_ID, str(connector_id)),
                        MANAGED_CATALOG_DETAIL_PROJECTION,
                        Unordered(),
                    ),
                )
                if connector is None:
                    return _MissingConnectorRow.NOT_FOUND
                configuration = await session.find_one(
                    MANAGED_CONFIGURATION_TABLE,
                    Query(
                        Equals(CONFIGURATION_CONNECTOR_ID, str(connector_id)),
                        AllFields(),
                        Unordered(),
                    ),
                )
            fields = pinned_configuration_fields(connector.configuration_schema_json)
            if configuration is None:
                return ManagedConnectorConfiguration(_summary(connector, False), fields, UnsavedConfiguration.NOT_SAVED)
            saved = check_configuration(fields, configuration.configuration.root)
            if not isinstance(saved, SavedConfiguration):
                raise _InvalidManagedCatalogRow("Invalid saved managed configuration")
            return ManagedConnectorConfiguration(_summary(connector, True), fields, saved)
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

    async def replace_configuration(
        self, connector_id: UUID, values: Mapping[str, object],
    ) -> ConfigurationReplacementResult:
        result = await self._replace_configuration(connector_id, values)
        if isinstance(result, _MissingConnectorRow):
            raise ManagedConnectorNotFound()
        return result

    async def _replace_configuration(
        self, connector_id: UUID, values: Mapping[str, object],
    ) -> ConfigurationReplacementResult | _MissingConnectorRow:
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                connector = await session.find_one(
                    MANAGED_CONNECTOR_TABLE,
                    Query(
                        Equals(CONNECTOR_ID, str(connector_id)),
                        MANAGED_CATALOG_DETAIL_PROJECTION,
                        Unordered(),
                    ),
                )
                if connector is None:
                    return _MissingConnectorRow.NOT_FOUND
                fields = pinned_configuration_fields(connector.configuration_schema_json)
                summary = _summary(connector, True)
                configuration = check_configuration(fields, values)
                if not isinstance(configuration, SavedConfiguration):
                    return configuration
                updated = ManagedConnectorConfiguration(summary, fields, configuration)
                await session.upsert(
                    MANAGED_CONFIGURATION_TABLE,
                    UpsertCommand(
                        key=ManagedConfigurationKey(connector_id=str(connector_id)),
                        row=ManagedConfigurationRow(
                            connector_id=str(connector_id),
                            configuration=ManagedValues(configuration.values),
                        ),
                    ),
                )
                await replace_configuration_generation(session, connector_id)
            return updated
        except (
            PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
            _InvalidManagedCatalogRow, UnsupportedManagedConfiguration,
        ):
            raise ManagedConfigurationWriteUnconfirmed() from None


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
