from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from messaging.in_memory import InMemoryEventCheckpointStore, InMemoryEventCheckpointStoreMessages
from messaging.ports import EventCheckpointStore, EventStream

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.messaging import InMemoryEventStream
from umbod.core.messaging import DatabaseEventCheckpointStore, DatabaseEventStream

MessagingAdapters = tuple[EventStream, EventCheckpointStore]


@pytest_asyncio.fixture(params=["memory", "database"])
async def messaging_adapters(request: pytest.FixtureRequest) -> AsyncIterator[MessagingAdapters]:
    if request.param == "memory":
        yield InMemoryEventStream("closed"), InMemoryEventCheckpointStore(
            InMemoryEventCheckpointStoreMessages()
        )
        return

    runtime = create_inmemory_runtime()
    try:
        yield DatabaseEventStream(runtime.database), DatabaseEventCheckpointStore(runtime.database)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_messaging_adapters_reject_negative_inputs(
    messaging_adapters: MessagingAdapters, subtests: pytest.Subtests,
) -> None:
    stream, store = messaging_adapters
    with subtests.test("stream sequence"):
        with pytest.raises(ValueError, match="sequence cannot be negative"):
            await stream.list_after(-1, 1)
    with subtests.test("stream limit"):
        with pytest.raises(ValueError, match="limit cannot be negative"):
            await stream.list_after(0, -1)
    with subtests.test("checkpoint sequence"):
        with pytest.raises(ValueError, match="sequence cannot be negative"):
            await store.save_last_processed_sequence("consumer", -1)
