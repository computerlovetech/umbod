import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from jsonschema import Draft202012Validator, FormatChecker

from tests.support.system_settings import save_raw_settings
from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime

from .webhook_receiver import Receiver, publish
from .wire import (
    CHANNEL, FEED, INBOX, MODERN, ORIGINAL, VERSIONS, Replica, WebhookReplica, WireVerifier, build_webhook_server,
    call, discover, event_rpc, http_client,
)

pytestmark = pytest.mark.asyncio

_CREATED = "filesystem.directory.child_created"
_NATIVE = "io.modelcontextprotocol/events"
_LEGACY = "2025-11-25"


def _target(receiver: Receiver, node: str) -> dict[str, Any]:
    return {
        "name": _CREATED, "arguments": {"node_id": node},
        "delivery": {"mode": "webhook", "url": receiver.url},
    }


def _subscription(receiver: Receiver, target: dict[str, Any]) -> dict[str, Any]:
    return {**target, "delivery": {**target["delivery"], "secret": receiver.secret}, "cursor": None}


async def _directory(client: httpx2.AsyncClient, parent: str, name: str) -> str:
    created = await call(
        client, "create_filesystem_directory", parent_id=parent, name=name,
        metadata={"content_type": {}, "attributes": {}},
    )
    return created["id"]


@pytest.mark.parametrize(("requested", "negotiated"), [("2025-03-26", "2025-03-26"), ("2099-01-01", _LEGACY)])
async def test_legacy_negotiation_preserves_sdk_versions_without_poll_or_stream(
    replica: Replica, requested: str, negotiated: str,
) -> None:
    async with replica() as client:
        handshake = await discover(client, requested)
        assert handshake["protocolVersion"] == negotiated
        assert handshake["capabilities"]["events"] == {}
        for method in ("events/poll", "events/stream"):
            assert (await event_rpc(client, method, name=INBOX, arguments={}))["error"]["code"] == -32601


@pytest.mark.parametrize(("version", "path"), [*((version, "/mcp") for version in VERSIONS), (MODERN, ORIGINAL)])
async def test_directory_webhook_refresh_filters_delivery_and_repeated_cancellation_stops_it(
    manual_replica: WebhookReplica, receiver: Receiver, version: str, path: str,
) -> None:
    async with manual_replica() as (client, events), manual_replica() as (writer, _):
        client.params = httpx2.URL(path).params
        capabilities = (await discover(client, version))["capabilities"]
        assert ("events" in capabilities) is (path != ORIGINAL)
        catalogue = (await event_rpc(client, "events/list"))["result"]
        definition = next(event for event in catalogue["events"] if event["name"] == _CREATED)
        root = (await call(writer, "filesystem_browse", operation="home"))["result"]["node"]["id"]
        watched = await _directory(writer, root, "watched")
        target = _target(receiver, watched)
        subscription = _subscription(receiver, target)
        assert receiver.secret.startswith("whsec_")
        result = (await event_rpc(client, "events/subscribe", **subscription))["result"]
        verification, = receiver.posts
        assert verification.body["type"] == "verification"
        assert verification.body["challenge"]
        assert verification.subscription_id == result["id"]
        assert datetime.fromisoformat(result["refreshBefore"]) > datetime.now(UTC)
        assert result["cursor"]
        assert result["truncated"] is False
        refreshed = (await event_rpc(client, "events/subscribe", **subscription))["result"]
        assert refreshed["id"] == result["id"]
        await _directory(writer, root, "unrelated")
        child = await _directory(writer, watched, "matching")
        await events.deliver_webhooks()
        _, delivery = receiver.posts
        assert delivery.subscription_id == result["id"]
        assert delivery.body["name"] == _CREATED
        assert delivery.body["data"] == {"node_id": watched, "child_id": child}
        Draft202012Validator(definition["payloadSchema"], format_checker=FormatChecker()).validate(delivery.body["data"])
        for _ in range(2):
            cancelled = (await event_rpc(client, "events/unsubscribe", **target))["result"]
            if version == MODERN:
                assert cancelled["resultType"] == "complete"
                assert set(cancelled) == {"resultType", "_meta"}
            else:
                assert cancelled == {}
        await _directory(writer, watched, "after")
        await events.deliver_webhooks()
        assert receiver.posts == [verification, delivery]
        assert receiver.attempts == ["/events", "/events"]


@pytest.mark.parametrize("version", [_LEGACY, MODERN])
async def test_invalid_inputs_and_failed_verification_never_activate_webhooks(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver, version: str,
) -> None:
    async with manual_replica() as (client, events):
        await discover(client, version)
        target = {"name": INBOX, "arguments": {}, "delivery": {"mode": "webhook", "url": receiver.url}}
        params = _subscription(receiver, target)
        malformed = "whsec_private-invalid"
        for invalid in (
            {**params, "arguments": {"private-key": "private-value"}},
            {**params, "delivery": {**target["delivery"], "secret": malformed}},
        ):
            error = (await event_rpc(client, "events/subscribe", **invalid))["error"]
            assert error["code"] == -32602
            assert all(value not in str(error) for value in (receiver.url, receiver.secret, malformed, "private-"))
        assert receiver.attempts == []
        receiver.status = 202
        error = (await event_rpc(client, "events/subscribe", **params))["error"]
        assert error["code"] == -32015
        assert error["data"]["reason"] == "challenge_failed"
        assert receiver.secret not in str(error) and receiver.url not in str(error)
        await publish(persistence, "private")
        await events.deliver_webhooks()
        assert receiver.attempts == ["/events"]
        assert [post.body["type"] for post in receiver.posts] == ["verification"]


async def test_inbox_webhook_can_be_refreshed_across_protocol_versions_but_not_cancelled_by_another_user(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with manual_replica() as (legacy, events), manual_replica() as (modern, _):
        await discover(legacy, _LEGACY)
        target = {"name": INBOX, "arguments": {}, "delivery": {"mode": "webhook", "url": receiver.url}}
        subscribed = (await event_rpc(legacy, "events/subscribe", **_subscription(receiver, target)))["result"]
        refreshed = (await receiver.subscribe(modern))["result"]
        assert refreshed["id"] == subscribed["id"]
        assert (await receiver.cancel(modern, "outsider"))["error"]["code"] == -32023
        await publish(persistence, "pending")
        await events.deliver_webhooks()
        verification, delivery = receiver.posts
        assert verification.subscription_id == delivery.subscription_id == subscribed["id"]
        assert delivery.body["data"]["event_type"] == "pending"
        assert (await event_rpc(legacy, "events/unsubscribe", **target))["result"] == {}


async def test_legacy_owner_and_modern_outsider_keep_independent_access_after_revocation(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with manual_replica() as (owner, events), manual_replica() as (outsider, _):
        root = (await call(owner, "filesystem_browse", operation="home"))["result"]["node"]["id"]
        target = _target(receiver, root)
        outsider.headers["authorization"] = "Bearer outsider"
        outsider.params = httpx2.URL(ORIGINAL).params
        await discover(owner, _LEGACY)
        params = _subscription(receiver, target)
        subscribed, denied = await asyncio.gather(
            event_rpc(owner, "events/subscribe", **params), event_rpc(outsider, "events/subscribe", **params),
        )
        assert denied["error"]["code"] == -32024
        cancelled = await event_rpc(outsider, "events/unsubscribe", **target)
        assert cancelled["result"]["resultType"] == "complete"
        await save_raw_settings(persistence.database, {"mcp_filesystem_enabled": False})
        catalogue = (await event_rpc(owner, "events/list"))["result"]
        assert [event["name"] for event in catalogue["events"]] == sorted([CHANNEL, FEED, INBOX])
        await events.deliver_webhooks()
        verification, terminated = receiver.posts
        assert verification.subscription_id == terminated.subscription_id == subscribed["result"]["id"]
        assert terminated.body["type"] == "terminated"
        assert terminated.body["error"]["code"] == -32024
        assert (await event_rpc(owner, "events/subscribe", **params))["error"]["code"] == -32024
        assert (await event_rpc(owner, "events/unsubscribe", **target))["error"]["code"] == -32024


async def test_legacy_session_neither_advertises_nor_serves_events_without_compatibility(
    native_replica: WebhookReplica, event_settings: AppConfig, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    enabled, _ = await build_webhook_server(event_settings, persistence, receiver.ssl_context)
    async with native_replica() as (native, _):
        for _ in range(2):
            async with http_client(enabled, "member", WireVerifier()) as client:
                advertised, original = await asyncio.gather(discover(client, MODERN), discover(native, MODERN))
                assert advertised["capabilities"]["events"] == {}
                assert "events" not in original["capabilities"]
                assert original["capabilities"]["extensions"][_NATIVE] == {}
                assert {k: v for k, v in advertised["capabilities"].items() if k != "events"} == original["capabilities"]
                assert (await discover(client, _LEGACY))["capabilities"]["events"] == {}
                assert (await event_rpc(client, "events/list"))["result"]["events"]
        capabilities = (await discover(native, "2025-03-26"))["capabilities"]
        assert "events" not in capabilities
        assert _NATIVE not in capabilities.get("extensions", {})
        for method in ("events/list", "events/poll", "events/subscribe", "events/unsubscribe"):
            assert (await event_rpc(native, method))["error"]["code"] == -32601
