from collections.abc import Mapping
from uuid import UUID

from umbod.core.persistence import (
    AllFields,
    Database,
    Equals,
    NoFilter,
    Query,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

from ..drafts.queries import shared_draft_ids
from .catalog import validate_configuration
from .catalog_models import (
    ManagedConfigurationRejected,
    ManagedConnectorConfiguration,
    ManagedConnectorSummary,
    ManagedPermissionTarget,
    ManagedToolInventory,
    ManagedToolInventoryAvailable,
    ManagedToolInventoryUnavailable,
    UnsavedConfiguration,
)
from .configuration_schema import pinned_configuration_fields
from .evidence import interpret_tool_inventory, read_tool_inventory
from .pinned_source import read_effective_pin_metadata, read_managed_connector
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
    ManagedValues,
)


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
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def list_permission_targets(self) -> tuple[ManagedPermissionTarget, ...]:
        try:
            async with self._database.read_session() as session:
                connectors = await session.find_many(
                    MANAGED_CONNECTOR_TABLE, Query(NoFilter(), MANAGED_CATALOG_DRAFT_PROJECTION, Unordered()),
                )
                shared = await shared_draft_ids(session, tuple(sorted({row.draft_id for row in connectors})))
                if not shared:
                    return ()
                catalogs = await session.find_many(
                    MANAGED_TOOL_CATALOG_TABLE, Query(NoFilter(), AllFields(), Unordered()),
                )
            keys_by_id = {
                catalog.connector_id: tuple(tool.operation_name for tool in inventory.tools)
                for catalog in catalogs
                if isinstance(inventory := interpret_tool_inventory(catalog.tool_keys), ManagedToolInventoryAvailable)
            }
            return tuple(
                ManagedPermissionTarget(UUID(connector.connector_id), connector.display_name, keys_by_id[connector.connector_id])
                for connector in connectors
                if connector.draft_id in shared and connector.connector_id in keys_by_id
            )
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def read_permission_target(self, connector_id: UUID) -> ManagedPermissionTarget:
        connector, inventory = await self._read_tool_inventory(connector_id)
        if isinstance(inventory, ManagedToolInventoryAvailable):
            return ManagedPermissionTarget(connector_id, connector.display_name, tuple(tool.operation_name for tool in inventory.tools))
        raise ManagedConnectorNotFound()

    async def read_tool_inventory(self, connector_id: UUID) -> ManagedToolInventory:
        _, inventory = await self._read_tool_inventory(connector_id)
        return inventory

    async def _read_tool_inventory(self, connector_id: UUID) -> tuple[ManagedCatalogRow, ManagedToolInventory]:
        try:
            async with self._database.read_session() as session:
                connector = await session.find_one(
                    MANAGED_CONNECTOR_TABLE, Query(Equals(CONNECTOR_ID, str(connector_id)), MANAGED_CATALOG_DRAFT_PROJECTION, Unordered()),
                )
                if connector is None:
                    raise ManagedConnectorNotFound()
                if not await shared_draft_ids(session, (connector.draft_id,)):
                    return connector, ManagedToolInventoryUnavailable.NOT_SAVED
                return connector, await read_tool_inventory(session, connector.connector_id)
        except ManagedConnectorNotFound:
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def require_connector(self, connector_id: UUID) -> None:
        try:
            async with self._database.read_session() as session:
                await read_managed_connector(session, connector_id)
        except ManagedConnectorNotFound:
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def read_configuration(
        self, connector_id: UUID
    ) -> ManagedConnectorConfiguration:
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
                    raise ManagedConnectorNotFound()
                configuration = await session.find_one(
                    MANAGED_CONFIGURATION_TABLE,
                    Query(
                        Equals(CONFIGURATION_CONNECTOR_ID, str(connector_id)),
                        AllFields(),
                        Unordered(),
                    ),
                )
            fields = pinned_configuration_fields(connector.configuration_schema_json)
            return ManagedConnectorConfiguration(
                _summary(connector, configuration is not None),
                fields,
                UnsavedConfiguration.NOT_SAVED
                if configuration is None
                else validate_configuration(fields, configuration.configuration.root),
            )
        except ManagedConnectorNotFound:
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def read_active_revision_id(self, connector_id: UUID) -> UUID:
        try:
            async with self._database.read_session() as session:
                managed = await read_managed_connector(session, connector_id)
                pin = await read_effective_pin_metadata(session, managed)
                return pin.revision.revision_id
        except ManagedConnectorNotFound:
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def replace_configuration(
        self, connector_id: UUID, values: Mapping[str, object],
    ) -> ManagedConnectorConfiguration:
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
                    raise ManagedConnectorNotFound()
                fields = pinned_configuration_fields(connector.configuration_schema_json)
                configuration = validate_configuration(fields, values)
                updated = ManagedConnectorConfiguration(_summary(connector, True), fields, configuration)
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
        except (ManagedConnectorNotFound, ManagedConfigurationRejected):
            raise
        except Exception:
            raise ManagedConfigurationWriteUnconfirmed() from None


def _summary(row: ManagedCatalogRow, configured: bool) -> ManagedConnectorSummary:
    if row.status != "inactive":
        raise ValueError("Invalid managed connector state")
    return ManagedConnectorSummary(
        UUID(row.connector_id),
        row.display_name,
        row.description,
        "inactive",
        configured,
    )
