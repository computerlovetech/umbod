from collections.abc import Mapping, Sequence
from typing import cast

from psycopg import AsyncConnection
from psycopg.rows import DictRow

from umbod.tracing import query_span
from umbod.core.persistence.query import (
    AllFields,
    ColumnType,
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
from umbod.infrastructure.persistence.postgresql.compiler import (
    CompiledStatement,
    PostgreSQLCompiler,
    _validate_table,
)
from umbod.infrastructure.persistence.postgresql.errors import translate_operation_failure
from umbod.infrastructure.persistence.postgresql.key_history import PostgreSQLKeyHistory
from umbod.infrastructure.persistence.postgresql.value_mapping import (
    PostgreSQLValueMapper,
)


class PostgreSQLReadSession:
    def __init__(
        self, connection: AsyncConnection[DictRow], compiler: PostgreSQLCompiler
    ) -> None:
        self._connection = connection
        self._compiler = compiler
        self._mapper = PostgreSQLValueMapper()

    async def find_one(
        self, table: Table[RowT, KeyT], query: Query[RowT, ResultT]
    ) -> ResultT | None:
        compiled = self._compiler.select(table, query, limit_one=True)
        with query_span("db.postgresql.query"), translate_operation_failure():
            async with self._connection.cursor() as cursor:
                await cursor.execute(compiled.statement, compiled.parameters)
                row = await cursor.fetchone()
        return self._decode_row(table, query, row) if row is not None else None

    async def find_many(
        self, table: Table[RowT, KeyT], query: Query[RowT, ResultT]
    ) -> Sequence[ResultT]:
        compiled = self._compiler.select(table, query, limit_one=False)
        with query_span("db.postgresql.query"), translate_operation_failure():
            async with self._connection.cursor() as cursor:
                await cursor.execute(compiled.statement, compiled.parameters)
                rows = await cursor.fetchall()
        return tuple(self._decode_row(table, query, row) for row in rows)

    def _decode_row(
        self,
        table: Table[RowT, KeyT],
        query: Query[RowT, ResultT],
        row: Mapping[str, object],
    ) -> ResultT:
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
        return cast(ResultT, _decode_result(table, canonical, query.projection))


class PostgreSQLWriteSession(PostgreSQLReadSession):
    def __init__(
        self, connection: AsyncConnection[DictRow], compiler: PostgreSQLCompiler
    ) -> None:
        super().__init__(connection, compiler)
        self._history = PostgreSQLKeyHistory(connection, compiler)

    async def insert(
        self, table: Table[RowT, KeyT], command: InsertCommand[RowT]
    ) -> bool:
        inserted = await self._execute(self._compiler.insert(table, command)) == 1
        if inserted:
            await self._history.advance_for_row(table, command.row)
        return inserted

    async def insert_generated_integer_key(
        self, table: Table[RowT, KeyT], command: GeneratedIntegerKeyInsertCommand[RowT]
    ) -> int:
        _validate_table(table)
        field = command.generated_field
        if (
            field not in table.key_codec.fields
            or field.codec.column_type is not ColumnType.INTEGER
        ):
            raise ValueError("Generated field must be an integer table key field")
        _encode_model(table, command.row, table.row_codec.fields)
        key = await self._history.next_key(table, field)
        await self._execute(
            self._compiler.generated_insert(table, command, generated_key=key)
        )
        await self._history.advance(table.name, field.name, key)
        return key

    async def upsert(
        self, table: Table[RowT, KeyT], command: UpsertCommand[RowT, KeyT]
    ) -> None:
        await self._execute(self._compiler.upsert(table, command))
        await self._history.advance_for_row(table, command.row)

    async def delete(self, table: Table[RowT, KeyT], query: DeleteQuery[RowT]) -> int:
        return await self._execute(self._compiler.delete(table, query))

    async def _execute(self, compiled: CompiledStatement) -> int:
        with query_span("db.postgresql.query"), translate_operation_failure():
            async with self._connection.cursor() as cursor:
                await cursor.execute(compiled.statement, compiled.parameters)
                return cursor.rowcount
