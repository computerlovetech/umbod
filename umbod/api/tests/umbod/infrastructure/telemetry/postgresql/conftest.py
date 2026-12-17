from collections.abc import AsyncIterator

import pytest_asyncio
from pydantic import SecretStr

from tests.umbod.infrastructure.persistence.postgresql.support import PostgreSQLNamespace, postgresql_namespace
from umbod.config import PostgreSQLConnectorStoreConfig
from umbod.infrastructure.telemetry.postgresql.database import PostgreSQLAnalyticsRuntime
from umbod.infrastructure.telemetry.retention_worker import ASYNCIO_ARCHIVE_RETENTION_SCHEDULE


@pytest_asyncio.fixture
async def pg_namespace() -> AsyncIterator[PostgreSQLNamespace]:
    async with postgresql_namespace() as namespace:
        yield namespace


@pytest_asyncio.fixture
async def pg_store(pg_namespace: PostgreSQLNamespace) -> PostgreSQLConnectorStoreConfig:
    return PostgreSQLConnectorStoreConfig(dsn=SecretStr(pg_namespace.dsn), schema=pg_namespace.schema)


@pytest_asyncio.fixture
async def pg_runtime(pg_store: PostgreSQLConnectorStoreConfig) -> AsyncIterator[PostgreSQLAnalyticsRuntime]:
    runtime = PostgreSQLAnalyticsRuntime(pg_store, 30, mode="server", schedule=ASYNCIO_ARCHIVE_RETENTION_SCHEDULE)
    try:
        await runtime.ensure_ready()
        yield runtime
    finally:
        await runtime.shutdown()
