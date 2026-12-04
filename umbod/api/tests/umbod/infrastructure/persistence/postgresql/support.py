import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, Error, sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import TupleRow

from umbod.core.persistence import Database


DSN_VARIABLE = "UMBOD_TEST_POSTGRES_DSN"


@dataclass(frozen=True)
class PostgreSQLNamespace:
    dsn: str = field(repr=False)
    schema: str
    control: AsyncConnection[TupleRow] = field(repr=False)

    @asynccontextmanager
    async def open_database(self, *, application_name: str = "") -> AsyncIterator[Database]:
        from umbod.infrastructure.persistence.postgresql import open_postgresql_database

        dsn = make_conninfo(self.dsn, application_name=application_name)
        async with open_postgresql_database(dsn, schema=self.schema) as database:
            yield database


async def _connect(dsn: str) -> AsyncConnection[TupleRow]:
    try:
        async with asyncio.timeout(5):
            return await AsyncConnection.connect(dsn, autocommit=True, connect_timeout=4)
    except (Error, TimeoutError):
        pass
    pytest.fail(
        f"Cannot connect to PostgreSQL using {DSN_VARIABLE}; check the DSN and that the server is reachable.",
        pytrace=False,
    )


@asynccontextmanager
async def postgresql_namespace() -> AsyncIterator[PostgreSQLNamespace]:
    dsn = os.environ.get(DSN_VARIABLE)
    if dsn is None:
        pytest.skip(f"Set {DSN_VARIABLE} to run tests against PostgreSQL.")
    if not dsn.strip():
        pytest.fail(f"{DSN_VARIABLE} must contain a PostgreSQL DSN.", pytrace=False)

    schema = f"umbod_test_{uuid4().hex}"
    identifier = sql.Identifier(schema)
    async with await _connect(dsn) as control:
        try:
            await control.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
            yield PostgreSQLNamespace(dsn, schema, control)
        finally:
            async with asyncio.timeout(5):
                await control.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(identifier))
