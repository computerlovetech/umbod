from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase


@asynccontextmanager
async def open_postgresql_database(
    dsn: str, *, schema: str
) -> AsyncIterator[PostgreSQLDatabase]:
    pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
        dsn,
        kwargs={"autocommit": True, "row_factory": dict_row},
        min_size=2,
        max_size=8,
        open=False,
        timeout=5.0,
    )
    database = PostgreSQLDatabase(pool, schema=schema)
    async with pool:
        await pool.wait(timeout=5.0)
        yield database
