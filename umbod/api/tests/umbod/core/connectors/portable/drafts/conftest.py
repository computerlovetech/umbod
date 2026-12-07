from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.portable.drafts import DatabaseDraftStore, PortableConnectorDrafts
from umbod.core.persistence import Database


@pytest_asyncio.fixture
async def draft_database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.fixture
def draft_store(draft_database: Database) -> DatabaseDraftStore:
    return DatabaseDraftStore(draft_database)


@pytest.fixture
def drafts(draft_store: DatabaseDraftStore) -> PortableConnectorDrafts:
    return PortableConnectorDrafts(draft_store)
