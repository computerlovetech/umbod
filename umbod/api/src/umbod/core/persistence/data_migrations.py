from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import cast

from pydantic import ConfigDict

from umbod.core.persistence.ports import Database, DatabaseSession, PersistenceOperationError, TransactionMode
from umbod.core.persistence.query import (
    AllFields, Equals, Field, InsertCommand, KeyCodec, Query, RowCodec, Table, TableIdentity, TextCodec, Unordered,
)
from umbod.proxies import Model


class DataMigrationKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    migration_id: str


class DataMigrationRecord(DataMigrationKey):
    completed_at: str


_MIGRATIONS = TableIdentity("data_migrations")
_MIGRATION_ID = Field[DataMigrationRecord, str](_MIGRATIONS, "migration_id", TextCodec())
_KEY_FIELDS = cast(tuple[Field[DataMigrationRecord, object], ...], (_MIGRATION_ID,))
DATA_MIGRATIONS_TABLE = Table(
    _MIGRATIONS,
    RowCodec(DataMigrationRecord, (*_KEY_FIELDS, Field(_MIGRATIONS, "completed_at", TextCodec()))),
    KeyCodec(DataMigrationKey, _KEY_FIELDS),
)


async def run_data_migration_once(
    database: Database, migration_id: str, action: Callable[[DatabaseSession], Awaitable[None]],
) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        query = Query[DataMigrationRecord, DataMigrationRecord](Equals(_MIGRATION_ID, migration_id), AllFields(), Unordered())
        if await session.find_one(DATA_MIGRATIONS_TABLE, query) is not None:
            return
        await action(session)
        marker = DataMigrationRecord(migration_id=migration_id, completed_at=datetime.now(UTC).isoformat())
        if not await session.insert(DATA_MIGRATIONS_TABLE, InsertCommand(row=marker)):
            raise PersistenceOperationError(f"Could not record completion of data migration {migration_id}")
