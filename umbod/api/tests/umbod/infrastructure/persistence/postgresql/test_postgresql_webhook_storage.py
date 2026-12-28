import asyncio

import pytest
from pydantic import SecretStr

from tests.persistence_runtime import create_persistence_runtime
from tests.umbod.infrastructure.persistence.postgresql.support import PostgreSQLNamespace
from umbod.config import PostgreSQLConnectorStoreConfig
from umbod.infrastructure import create_encrypted_webhook_store


@pytest.mark.asyncio
async def test_concurrent_replicas_replace_whole_records(namespace: PostgreSQLNamespace) -> None:
    config = PostgreSQLConnectorStoreConfig(dsn=SecretStr(namespace.dsn), schema=namespace.schema)
    first = create_persistence_runtime(config)
    second = create_persistence_runtime(config)
    try:
        left = create_encrypted_webhook_store(first, encryption_key="shared")
        right = create_encrypted_webhook_store(second, encryption_key="shared")
        choices = ({"cursor": "left", "attempts": 2}, {"cursor": "right", "attempts": 4})
        await asyncio.gather(
            left.put("progress", choices[0], ttl=60),
            right.put("progress", choices[1], ttl=60),
        )
        saved = await left.get("progress")
        assert saved in choices
        assert await right.get("progress") == saved
    finally:
        await asyncio.gather(first.shutdown(), second.shutdown())


@pytest.mark.asyncio
async def test_concurrent_cleanup_preserves_renewal_across_workers(namespace: PostgreSQLNamespace) -> None:
    config = PostgreSQLConnectorStoreConfig(dsn=SecretStr(namespace.dsn), schema=namespace.schema)
    first = create_persistence_runtime(config)
    second = create_persistence_runtime(config)
    try:
        left = create_encrypted_webhook_store(first, encryption_key="shared")
        right = create_encrypted_webhook_store(second, encryption_key="shared")
        await left.put("lease", {"active": False}, ttl=0.001)
        await asyncio.sleep(0.01)
        assert await right.get("lease") is None
        await asyncio.gather(
            left.put("lease", {"active": True}, ttl=60),
            right.put("other", {"cursor": "saved"}),
        )
        assert await right.get("lease") == {"active": True}
        assert await right.delete("lease")
        assert await left.get("lease") is None
    finally:
        await asyncio.gather(first.shutdown(), second.shutdown())
