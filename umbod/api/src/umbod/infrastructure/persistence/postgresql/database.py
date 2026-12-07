from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from hashlib import blake2b

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from umbod.core.persistence.ports import (
    DatabaseSession,
    PersistenceBusyError,
    ReadSession,
    TransactionMode,
)
from umbod.core.persistence.query import Table
from umbod.infrastructure.persistence.postgresql.compiler import PostgreSQLCompiler
from umbod.infrastructure.persistence.postgresql.errors import translate_session_failure
from umbod.infrastructure.persistence.postgresql.key_history import (
    PostgreSQLKeyHistory,
    table_exists,
)
from umbod.infrastructure.persistence.postgresql.session import (
    PostgreSQLReadSession,
    PostgreSQLWriteSession,
)
from umbod.proxies import PydanticModel

_TRY_CHECKOUT_TIMEOUT = 0.1


class PostgreSQLDatabase:
    def __init__(
        self, pool: AsyncConnectionPool[AsyncConnection[DictRow]], *, schema: str
    ) -> None:
        self._pool = pool
        self._compiler = PostgreSQLCompiler(schema)
        digest = blake2b(schema.encode(), digest_size=8, person=b"umbod-write").digest()
        self._write_lock = int.from_bytes(digest, byteorder="big", signed=True)

    async def ensure_schema(
        self, tables: Sequence[Table[PydanticModel, PydanticModel]]
    ) -> None:
        async with self._write_connection(
            TransactionMode.SERIALIZED_WRITE
        ) as connection:
            history = PostgreSQLKeyHistory(connection, self._compiler)
            await history.ensure_registry()
            async with connection.cursor() as cursor:
                for table in tables:
                    compiled = self._compiler.create_table(table)
                    exists = await table_exists(
                        connection, self._compiler.table_identifier(table.name)
                    )
                    await history.ensure_policy(table, exists=exists)
                    if not exists:
                        await cursor.execute(compiled.statement, compiled.parameters)

    @asynccontextmanager
    async def schema_connection(self) -> AsyncIterator[AsyncConnection[DictRow]]:
        async with self._write_connection(
            TransactionMode.SERIALIZED_WRITE
        ) as connection:
            yield connection

    @asynccontextmanager
    async def read_session(self) -> AsyncIterator[ReadSession]:
        async with translate_session_failure(self._read_connection()) as connection:
            yield PostgreSQLReadSession(connection, self._compiler)

    @asynccontextmanager
    async def session(self, *, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with translate_session_failure(self._write_connection(mode)) as connection:
            yield PostgreSQLWriteSession(connection, self._compiler)

    @asynccontextmanager
    async def _read_connection(self) -> AsyncIterator[AsyncConnection[DictRow]]:
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
            )
            yield connection

    @asynccontextmanager
    async def _write_connection(
        self, mode: TransactionMode
    ) -> AsyncIterator[AsyncConnection[DictRow]]:
        async with AsyncExitStack() as stack:
            connection = await self._checkout(stack, mode)
            async with connection.transaction():
                await connection.execute(
                    "SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ WRITE"
                )
                await self._acquire_write_lock(connection, mode)
                yield connection

    async def _checkout(
        self, stack: AsyncExitStack, mode: TransactionMode
    ) -> AsyncConnection[DictRow]:
        if mode is not TransactionMode.TRY_SERIALIZED_WRITE:
            return await stack.enter_async_context(self._pool.connection())
        try:
            return await stack.enter_async_context(
                self._pool.connection(timeout=_TRY_CHECKOUT_TIMEOUT)
            )
        except PoolTimeout:
            raise PersistenceBusyError("Persistence connection is unavailable") from None

    async def _acquire_write_lock(
        self, connection: AsyncConnection[DictRow], mode: TransactionMode
    ) -> None:
        async with connection.cursor() as cursor:
            if mode is TransactionMode.TRY_SERIALIZED_WRITE:
                await cursor.execute(
                    "SELECT pg_catalog.pg_try_advisory_xact_lock(%s::bigint) AS locked",
                    (self._write_lock,),
                )
                if await cursor.fetchone() != {"locked": True}:
                    raise PersistenceBusyError("Persistence write lock is unavailable")
            else:
                await cursor.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(%s::bigint)",
                    (self._write_lock,),
                )
