import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.umbod.mcp.events.webhook_receiver import Receiver, publish, receiver as receiver
from tests.umbod.mcp.events.wire import DELIVERY_INTERVAL, create_webhook_replica, event_settings as event_settings
from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.mcp.events import PublicEvents


@pytest.mark.asyncio
async def test_failed_post_retries_with_stable_message_id_after_sqlite_restart(
    event_settings: AppConfig, tmp_path: Path, receiver: Receiver,
) -> None:
    @asynccontextmanager
    async def durable_replica() -> AsyncIterator[tuple[httpx2.AsyncClient, PublicEvents, PersistenceRuntime]]:
        runtime = await prepared_sqlite_runtime(tmp_path / "events.sqlite")
        try:
            async with create_webhook_replica(event_settings, runtime, receiver.ssl_context) as (client, events):
                yield client, events, runtime
        finally:
            await runtime.shutdown()

    async with durable_replica() as (client, events, runtime):
        subscription = (await receiver.subscribe(client))["result"]
        await publish(runtime, "retry")
        receiver.status = 503
        await events.deliver_webhooks()
        _, failure = receiver.posts
        assert failure.body["data"]["event_type"] == "retry"
    receiver.status = 200
    await asyncio.sleep(DELIVERY_INTERVAL)
    async with durable_replica() as (_, events, _):
        await events.deliver_webhooks()
        _, _, retry = receiver.posts
        assert retry.subscription_id == failure.subscription_id == subscription["id"]
        assert retry.message_id == failure.message_id
        assert retry.body["eventId"] == failure.body["eventId"]
    async with durable_replica() as (_, events, runtime):
        await publish(runtime, "next")
        await events.deliver_webhooks()
        assert [post.body["data"]["event_type"] for post in receiver.posts[1:]] == ["retry", "retry", "next"]
