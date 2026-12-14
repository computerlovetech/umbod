from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

from umbod.tracing import query_span
from umbod.core.persistence.query import (
    ColumnType,
    Field,
    KeyT,
    NonReusingIntegerKeyCodec,
    RowT,
    Table,
    _encode_model,
    _portable_integer,
)
from umbod.infrastructure.persistence.postgresql.compiler import (
    PostgreSQLCompiler,
    identifier,
)
from umbod.infrastructure.persistence.postgresql.errors import translate_operation_failure

_HISTORY_TABLE_NAME = "__umbod_integer_key_history"


async def table_exists(
    connection: AsyncConnection[DictRow], name: sql.Identifier
) -> bool:
    async with connection.cursor() as cursor:
        await cursor.execute(
            "SELECT relkind::text AS kind FROM pg_catalog.pg_class WHERE oid = pg_catalog.to_regclass(%s)",
            (name.as_string(connection),),
        )
        relation = await cursor.fetchone()
    if relation is None:
        return False
    if relation["kind"] != "r":
        raise ValueError(
            f"PostgreSQL relation {name.as_string(connection)} is not a table"
        )
    return True


class PostgreSQLKeyHistory:
    def __init__(
        self, connection: AsyncConnection[DictRow], compiler: PostgreSQLCompiler
    ) -> None:
        self._connection = connection
        self._compiler = compiler
        self._history = compiler.table_identifier(_HISTORY_TABLE_NAME)

    async def ensure_registry(self) -> None:
        if await table_exists(self._connection, self._history):
            return
        await self._connection.execute(
            sql.SQL(
                "CREATE TABLE {} (table_name TEXT PRIMARY KEY, "
                "field_name TEXT NOT NULL, highest BIGINT NOT NULL CHECK (highest >= 0))"
            ).format(self._history)
        )

    async def ensure_policy(self, table: Table[RowT, KeyT], *, exists: bool) -> None:
        if not isinstance(table.key_codec, NonReusingIntegerKeyCodec):
            return
        field_name = table.key_codec.fields[0].name
        async with self._connection.cursor() as cursor:
            await cursor.execute(
                sql.SQL("SELECT field_name FROM {} WHERE table_name = %s").format(
                    self._history
                ),
                (table.name,),
            )
            registered = await cursor.fetchone()
            if registered == {"field_name": field_name}:
                return
            if registered is not None or exists:
                raise ValueError(
                    f"PostgreSQL table {table.name!r} requires an explicit migration to enable non-reusing keys"
                )
            await cursor.execute(
                sql.SQL(
                    "INSERT INTO {} (table_name, field_name, highest) VALUES (%s, %s, 0)"
                ).format(self._history),
                (table.name, field_name),
            )

    async def next_key(self, table: Table[RowT, KeyT], field: Field[RowT, int]) -> int:
        statement = sql.SQL(
            "SELECT GREATEST(COALESCE(MAX({field}), 0), "
            "COALESCE((SELECT highest FROM {history} WHERE table_name = %s AND field_name = %s), 0)) AS highest "
            "FROM {table}"
        ).format(
            field=identifier(field.name),
            history=self._history,
            table=self._compiler.table_identifier(table.name),
        )
        with query_span("db.postgresql.query"), translate_operation_failure():
            async with self._connection.cursor() as cursor:
                await cursor.execute(statement, (table.name, field.name))
                result = await cursor.fetchone()
        if result is None:
            raise RuntimeError("PostgreSQL did not return integer key history")
        return _portable_integer(_portable_integer(result["highest"]) + 1)

    async def advance_for_row(self, table: Table[RowT, KeyT], row: RowT) -> None:
        fields = table.key_codec.fields
        if len(fields) == 1 and fields[0].codec.column_type is ColumnType.INTEGER:
            field_name = fields[0].name
            values = _encode_model(table, row, fields)
            await self.advance(
                table.name, field_name, _portable_integer(values[field_name])
            )

    async def advance(self, table_name: str, field_name: str, key: int) -> None:
        statement = sql.SQL(
            "UPDATE {} SET highest = %s WHERE table_name = %s AND field_name = %s AND highest < %s"
        ).format(self._history)
        with query_span("db.postgresql.query"), translate_operation_failure():
            await self._connection.execute(statement, (key, table_name, field_name, key))
