import asyncio

from umbod.core.filesystem.stores.namespaces import adopt_existing_homes
from umbod.infrastructure.persistence.group_reconciliation import reconcile_group_catalogue
from umbod.infrastructure.persistence.schema_preparation import APPLICATION_PERSISTENCE_TABLES
from umbod.infrastructure.persistence.sqlite.current_schema import ensure_current_schema_objects
from umbod.infrastructure.persistence.sqlite.database import SQLiteDatabase
from umbod.infrastructure.persistence.sqlite.legacy_schema import (
    backfill_group_instance_reservations,
    upgrade_legacy_schema,
)


_SCHEMA_PREPARATION_LOCK = asyncio.Lock()
_SQLITE_SPECIFIC_TABLE_NAMES = frozenset(
    {
        "connector_capability_description_overrides",
        "messaging_checkpoints",
    }
)


class SQLiteCurrentSchemaPreparation:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    async def execute(self) -> None:
        async with _SCHEMA_PREPARATION_LOCK:
            generic_tables = tuple(
                table
                for table in APPLICATION_PERSISTENCE_TABLES
                if table.name not in _SQLITE_SPECIFIC_TABLE_NAMES
            )
            await self._database.ensure_schema(generic_tables)
            async with self._database.schema_connection() as connection:
                await upgrade_legacy_schema(connection)
                await ensure_current_schema_objects(connection)
                await backfill_group_instance_reservations(connection)
            await reconcile_group_catalogue(self._database)
            await adopt_existing_homes(self._database)
