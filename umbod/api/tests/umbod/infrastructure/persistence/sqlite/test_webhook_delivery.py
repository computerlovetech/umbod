from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.umbod.mcp.events.webhook_receiver import Receiver, publish, receiver as receiver
from tests.umbod.mcp.events.wire import create_replica
from tests.umbod.mcp.test_public_group_membership import entra_settings as entra_settings
from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime


@pytest.mark.asyncio
async def test_failed_post_retries_with_stable_message_id_after_sqlite_restart(
    entra_settings: AppConfig, tmp_path: Path, receiver: Receiver, monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def durable_replica() -> AsyncIterator[tuple[httpx2.AsyncClient, PersistenceRuntime]]:
        runtime = await prepared_sqlite_runtime(tmp_path / "events.sqlite")
        try:
            async with create_replica(entra_settings, runtime, monkeypatch) as client:
                await receiver.started()
                yield client, runtime
        finally:
            await runtime.shutdown()

    async with durable_replica() as (client, runtime):
        subscription = (await receiver.subscribe(client))["result"]
        await publish(runtime, "retry")
        receiver.status = 503
        await receiver.send()
        _, failure = receiver.posts
        assert failure.body["data"]["event_type"] == "retry"
    receiver.status = 200
    receiver.now += timedelta(minutes=3)
    async with durable_replica():
        _, _, retry = receiver.posts
        assert retry.subscription_id == failure.subscription_id == subscription["id"]
        assert retry.message_id == failure.message_id
        assert retry.body["eventId"] == failure.body["eventId"]
    async with durable_replica() as (client, runtime):
        await publish(runtime, "next")
        await receiver.send()
        assert [post.body["data"]["event_type"] for post in receiver.posts[1:]] == ["retry", "retry", "next"]
