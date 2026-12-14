import aiosqlite

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import cast

from umbod.proxies import PydanticModel
from umbod.core.persistence.ports import DatabaseSession, ReadSession, TransactionMode
from umbod.tracing import query_span
from umbod.core.persistence.query import (
    AllFields,
    DeleteQuery,
    GeneratedIntegerKeyInsertCommand,
    InsertCommand,
    KeyT,
    PersistenceDecodingError,
    Query,
    ResultT,
    RowT,
    Table,
    UpsertCommand,
    _decode_result,
    _encode_model,
)
from umbod.infrastructure.connections import ConnectionProvider
from umbod.infrastructure.persistence.sqlite.cancellation import interruptible_transaction
from umbod.infrastructure.persistence.sqlite.compiler import CompiledStatement, SQLiteCompiler
from umbod.infrastructure.persistence.sqlite.errors import (
    translate_fetch_failure,
    translate_operation_failure,
    translate_session_failure,
)
from umbod.infrastructure.persistence.sqlite.schema_validation import (
    validate_non_reusing_key_schema,
)
from umbod.infrastructure.persistence.sqlite.value_mapping import SQLiteValueMapper


class _SQLiteReadSession:
    def __init__(self, connection: aiosqlite.Connection) -> None:
        self._connection = connection
        self._mapper = SQLiteValueMapper()
        self._compiler = SQLiteCompiler(self._mapper)

    async def find_one(
        self, table: Table[RowT, KeyT], query: Query[RowT, ResultT]
    ) -> ResultT | None:
        compiled = self._compiler.select(table, query, limit_one=True)
        async with self._execute(compiled) as cursor:
            with translate_fetch_failure(table.name):
                row = await cursor.fetchone()
        if row is None:
            return None
        return cast(ResultT, self._decode_row(table, query, dict(row)))

    async def find_many(
        self, table: Table[RowT, KeyT], query: Query[RowT, ResultT]
    ) -> Sequence[ResultT]:
        compiled = self._compiler.select(table, query, limit_one=False)
        async with self._execute(compiled) as cursor:
            with translate_fetch_failure(table.name):
                rows = await cursor.fetchall()
        return tuple(cast(ResultT, self._decode_row(table, query, dict(row))) for row in rows)

    @asynccontextmanager
    async def _execute(self, compiled: CompiledStatement) -> AsyncIterator[aiosqlite.Cursor]:
        with query_span("db.sqlite.query"), translate_operation_failure():
            cursor = await self._connection.execute(compiled.statement, compiled.parameters)
            async with cursor:
                yield cursor

    def _decode_row(
        self, table: Table[RowT, KeyT], query: Query[RowT, ResultT], row: dict[str, object]
    ) -> RowT | ResultT:
        fields = (
            table.row_codec.fields
            if isinstance(query.projection, AllFields)
            else query.projection.fields
        )
        canonical: dict[str, object] = {}
        for field in fields:
            try:
                canonical[field.name] = self._mapper.unbind(
                    field.codec.column_type, row[field.name]
                )
            except (KeyError, TypeError, ValueError) as error:
                raise PersistenceDecodingError(table.name, field.name, error) from error
        return _decode_result(table, canonical, query.projection)


class _SQLiteDatabaseSession(_SQLiteReadSession):
    async def insert(self, table: Table[RowT, KeyT], command: InsertCommand[RowT]) -> bool:
        compiled = self._compiler.insert(table, command)
        try:
            async with self._execute(compiled):
                pass
        except aiosqlite.IntegrityError:
            keys = _encode_model(table, command.row, table.key_codec.fields)
            lookup = self._compiler.key_exists(table, keys)
            async with self._execute(lookup) as cursor:
                exists = await cursor.fetchone()
            if exists is not None:
                return False
            raise
        return True

    async def insert_generated_integer_key(
        self, table: Table[RowT, KeyT], command: GeneratedIntegerKeyInsertCommand[RowT]
    ) -> int:
        compiled = self._compiler.insert_generated_integer_key(table, command)
        async with self._execute(compiled) as cursor:
            generated_value = cursor.lastrowid
        if generated_value is None:
            raise RuntimeError("SQLite did not return a generated integer key")
        return int(generated_value)

    async def upsert(self, table: Table[RowT, KeyT], command: UpsertCommand[RowT, KeyT]) -> None:
        compiled = self._compiler.upsert(table, command)
        async with self._execute(compiled):
            pass

    async def delete(self, table: Table[RowT, KeyT], query: DeleteQuery[RowT]) -> int:
        compiled = self._compiler.delete(table, query)
        async with self._execute(compiled) as cursor:
            return int(cursor.rowcount)


class SQLiteDatabase:
    def __init__(self, connections: ConnectionProvider[aiosqlite.Connection]) -> None:
        self._connections = connections

    async def ensure_schema(self, tables: Sequence[Table[PydanticModel, PydanticModel]]) -> None:
        compiler = SQLiteCompiler(SQLiteValueMapper())
        async with self._connections.get_connection() as connection:
            async with interruptible_transaction(connection):
                cursor = await connection.execute("PRAGMA journal_mode=WAL")
                await cursor.close()
                cursor = await connection.execute("BEGIN IMMEDIATE")
                await cursor.close()
                for table in tables:
                    compiled = compiler.create_table(table)
                    cursor = await connection.execute(compiled.statement, compiled.parameters)
                    await cursor.close()
                    await validate_non_reusing_key_schema(connection, table)
                await connection.commit()

    @asynccontextmanager
    async def schema_connection(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._connections.get_connection() as connection:
            async with interruptible_transaction(connection):
                cursor = await connection.execute("BEGIN IMMEDIATE")
                await cursor.close()
                yield connection
                await connection.commit()

    @asynccontextmanager
    async def read_session(self) -> AsyncIterator[ReadSession]:
        async with translate_session_failure(self._read_connection()) as connection:
            yield _SQLiteReadSession(connection)

    @asynccontextmanager
    async def session(self, *, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with translate_session_failure(self._write_connection(mode)) as connection:
            yield _SQLiteDatabaseSession(connection)

    @asynccontextmanager
    async def _read_connection(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._connections.get_connection() as connection:
            async with interruptible_transaction(connection):
                for statement in ("PRAGMA query_only=ON", "BEGIN"):
                    cursor = await connection.execute(statement)
                    await cursor.close()
                yield connection

    @asynccontextmanager
    async def _write_connection(self, mode: TransactionMode) -> AsyncIterator[aiosqlite.Connection]:
        async with self._connections.get_connection() as connection:
            async with interruptible_transaction(connection):
                if mode is TransactionMode.TRY_SERIALIZED_WRITE:
                    cursor = await connection.execute("PRAGMA busy_timeout=0")
                    await cursor.close()
                statement = "BEGIN" if mode is TransactionMode.READ_WRITE else "BEGIN IMMEDIATE"
                cursor = await connection.execute(statement)
                await cursor.close()
                yield connection
                await connection.commit()
