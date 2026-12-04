from collections.abc import AsyncIterator

import pytest_asyncio

from tests.umbod.infrastructure.persistence.postgresql.support import PostgreSQLNamespace, postgresql_namespace


@pytest_asyncio.fixture
async def namespace() -> AsyncIterator[PostgreSQLNamespace]:
    async with postgresql_namespace() as created:
        yield created
