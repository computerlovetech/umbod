from collections.abc import AsyncIterator
from typing import cast

import pytest
import pytest_asyncio

from umbod.core.persistence import Database
from tests.umbod.infrastructure.persistence.adapters import DATABASE_ADAPTERS, DatabaseAdapter


@pytest_asyncio.fixture(params=DATABASE_ADAPTERS, ids=[adapter.name for adapter in DATABASE_ADAPTERS])
async def database(request: pytest.FixtureRequest) -> AsyncIterator[Database]:
    adapter = cast(DatabaseAdapter, request.param)
    async with adapter.open_database(request) as database:
        yield database
