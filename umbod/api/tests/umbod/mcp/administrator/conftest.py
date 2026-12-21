from collections.abc import AsyncIterator

import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.persistence import PersistenceRuntime


@pytest_asyncio.fixture
async def shared_persistence() -> AsyncIterator[PersistenceRuntime]:
    persistence = await prepared_inmemory_runtime()
    try:
        yield persistence
    finally:
        await persistence.shutdown()
