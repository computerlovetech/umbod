import asyncio
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from key_value.aio.protocols import AsyncKeyValue

from tests.persistence_runtime import create_inmemory_runtime, prepared_inmemory_runtime
from umbod.core.persistence import AllFields, InsertCommand, NoFilter, Query, TransactionMode, Unordered
from umbod.infrastructure import create_encrypted_webhook_store
from umbod.infrastructure.key_value.webhook_records import WEBHOOK_TABLE, WebhookRecord


@pytest.mark.asyncio
async def test_empty_secret_rejected_at_construction() -> None:
    runtime = create_inmemory_runtime()
    try:
        with pytest.raises(ValueError, match="shared secret"):
            create_encrypted_webhook_store(runtime, encryption_key="")
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture
async def store() -> AsyncIterator[AsyncKeyValue]:
    runtime = create_inmemory_runtime()
    try:
        yield create_encrypted_webhook_store(runtime, encryption_key="shared")
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_collection_scopes_overwrite_and_delete(store: AsyncKeyValue) -> None:
    await store.put("key", {"position": 1}, collection="a")
    await store.put("key", {"position": 2}, collection="b")
    await store.put("key", {"position": 3}, collection="a")
    assert await store.get("key", collection="a") == {"position": 3}
    assert await store.delete("key", collection="a")
    assert not await store.delete("key", collection="a")
    assert await store.get("key", collection="a") is None
    assert await store.get("key", collection="b") == {"position": 2}


@pytest.mark.asyncio
async def test_expired_records_are_invisible_before_next_write(store: AsyncKeyValue) -> None:
    await store.put("lease", {"active": True}, ttl=0.001)
    await asyncio.sleep(0.01)
    assert await store.get("lease") is None
    assert not await store.delete("lease")
    await store.put("lease", {"active": False}, ttl=60)
    assert await store.get("lease") == {"active": False}


@pytest.mark.asyncio
async def test_invalid_json_cannot_replace_progress(store: AsyncKeyValue) -> None:
    await store.put("progress", {"cursor": "saved"})
    with pytest.raises(TypeError):
        await store.put("progress", {"cursor": object()})
    assert await store.get("progress") == {"cursor": "saved"}


@pytest.mark.asyncio
async def test_writes_purge_expired_rows_in_bounded_batches() -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        async with runtime.database.session(mode=TransactionMode.READ_WRITE) as session:
            for index in range(35):
                row = WebhookRecord(address=str(index), expires_us=index, ciphertext="expired")
                await session.insert(WEBHOOK_TABLE, InsertCommand(row=row))
        store = create_encrypted_webhook_store(runtime, encryption_key="shared")
        await store.put("active", {"cursor": "saved"})
        async with runtime.database.read_session() as session:
            rows = await session.find_many(WEBHOOK_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        assert len(rows) == 4
        await store.put("active", {"cursor": "new"})
        async with runtime.database.read_session() as session:
            rows = await session.find_many(WEBHOOK_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        assert len(rows) == 1
        assert await store.get("active") == {"cursor": "new"}
    finally:
        await runtime.shutdown()
