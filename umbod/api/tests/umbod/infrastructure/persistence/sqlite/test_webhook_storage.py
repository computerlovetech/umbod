import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
import pytest_asyncio
from cryptography.exceptions import InvalidTag

from tests.persistence_runtime import create_sqlite_runtime
from umbod.infrastructure import create_encrypted_webhook_store


@pytest_asyncio.fixture
async def legacy_database(tmp_path: Path) -> Path:
    path = tmp_path / "events.sqlite"
    runtime = create_sqlite_runtime(path)
    try:
        await runtime.readiness.ensure_ready()
    finally:
        await runtime.shutdown()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO messaging_webhooks (address, expires_us, ciphertext) VALUES (?, ?, ?)",
            (
                "4ce87e5b8ce452ba4f7d7747083c7e834f30c580b026684bedb3a7a4742c4700",
                9223372036854775807,
                "yAhWUjM4D0PGQ1XvBpP0PIva+s6XX+cqvRrg3FX4ewjkc1F/EI+3xwwZRRJ8"
                "K7Upudv8xNbUWmoSjP7RyAtKsoQwswf1GaMEjataE4UuuHheYJNXcQpmroMx",
            ),
        )
    return path


@pytest.mark.asyncio
async def test_legacy_record_can_be_read_while_another_worker_holds_writer(legacy_database: Path) -> None:
    runtime = create_sqlite_runtime(legacy_database)
    try:
        await runtime.readiness.ensure_ready()
        store = create_encrypted_webhook_store(runtime, encryption_key="shared")
        with closing(sqlite3.connect(legacy_database)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            assert await store.get("subscription", collection="events") == {
                "secret": "legacy-secret", "claims": {"groups": ["private"]}
            }
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE messaging_webhooks SET ciphertext = 'AAAA' || substr(ciphertext, 5)",
        "UPDATE messaging_webhooks SET expires_us = expires_us - 1",
    ],
)
async def test_tampering_with_active_record_fails_closed(legacy_database: Path, statement: str) -> None:
    with closing(sqlite3.connect(legacy_database)) as connection, connection:
        connection.execute(statement)
    runtime = create_sqlite_runtime(legacy_database)
    try:
        store = create_encrypted_webhook_store(runtime, encryption_key="shared")
        with pytest.raises(InvalidTag):
            await store.get("subscription", collection="events")
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_concurrent_sqlite_replicas_commit_both_writes(tmp_path: Path) -> None:
    path = tmp_path / "events.sqlite"
    first = create_sqlite_runtime(path)
    second = create_sqlite_runtime(path)
    try:
        left = create_encrypted_webhook_store(first, encryption_key="shared")
        right = create_encrypted_webhook_store(second, encryption_key="shared")
        await first.readiness.ensure_ready()
        await second.readiness.ensure_ready()
        for position in range(10):
            progress = {"cursor": position}
            await asyncio.gather(
                left.put("first", progress, ttl=60),
                right.put("second", progress, ttl=60),
            )
            assert await left.get("second") == progress
            assert await right.get("first") == progress
    finally:
        await first.shutdown()
        await second.shutdown()


@pytest.mark.asyncio
async def test_sqlite_replicas_share_encrypted_progress_across_restart(tmp_path: Path) -> None:
    path = tmp_path / "events.sqlite"
    first = create_sqlite_runtime(path)
    second = create_sqlite_runtime(path)
    subscription = {"secret": "receiver-secret", "claims": {"groups": ["private-group"]}}
    try:
        writer = create_encrypted_webhook_store(first, encryption_key="shared")
        reader = create_encrypted_webhook_store(second, encryption_key="shared")
        await writer.put("subscription", subscription, ttl=60)
        assert await reader.get("subscription") == subscription
        await reader.put("progress", {"cursor": "saved"}, ttl=60)
    finally:
        await first.shutdown()
        await second.shutdown()
    contents = path.read_bytes()
    assert b"receiver-secret" not in contents
    assert b"private-group" not in contents
    reopened = create_sqlite_runtime(path)
    try:
        store = create_encrypted_webhook_store(reopened, encryption_key="shared")
        assert await store.get("progress") == {"cursor": "saved"}
        with pytest.raises(InvalidTag):
            await create_encrypted_webhook_store(reopened, encryption_key="other").get("subscription")
    finally:
        await reopened.shutdown()
