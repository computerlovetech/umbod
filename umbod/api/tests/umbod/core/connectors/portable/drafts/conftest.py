from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.portable.drafts import DatabaseDraftStore, PortableConnectorDrafts


@pytest_asyncio.fixture
async def draft_store() -> AsyncIterator[DatabaseDraftStore]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield DatabaseDraftStore(runtime.database)
    finally:
        await runtime.shutdown()


@pytest.fixture
def drafts(draft_store: DatabaseDraftStore) -> PortableConnectorDrafts:
    return PortableConnectorDrafts(draft_store)
