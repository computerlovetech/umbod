from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Self

from psycopg import AsyncConnection, Error, OperationalError
from psycopg.abc import ConnParam
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase


class _RedactedPostgreSQLConnection(AsyncConnection[DictRow]):
    @classmethod
    async def connect(cls, conninfo: str, **kwargs: ConnParam) -> Self:
        try:
            return await super().connect(
                conninfo, autocommit=True, row_factory=dict_row, **kwargs
            )
        except Error, OSError, ValueError:
            raise OperationalError(
                "PostgreSQL connection failed; check the server and credentials"
            ) from None


def create_postgresql_pool(dsn: str) -> AsyncConnectionPool[AsyncConnection[DictRow]]:
    try:
        conninfo_to_dict(dsn)
    except Error, ValueError:
        raise ValueError("Invalid PostgreSQL connection settings") from None
    return AsyncConnectionPool(
        dsn,
        connection_class=_RedactedPostgreSQLConnection,
        kwargs={"connect_timeout": 4},
        min_size=2,
        max_size=8,
        open=False,
        timeout=5.0,
    )


@asynccontextmanager
async def open_postgresql_database(
    dsn: str, *, schema: str
) -> AsyncIterator[PostgreSQLDatabase]:
    pool = create_postgresql_pool(dsn)
    database = PostgreSQLDatabase(pool, schema=schema)
    async with pool:
        await pool.wait(timeout=5.0)
        yield database
