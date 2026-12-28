from datetime import datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastmcp.server.auth import AccessToken

from tests.support.explicit_group_grants import register_group_instance
from tests.support.provider_group_mappings import set_mappings
from tests.support.system_settings import save_raw_settings
from tests.umbod.mcp.test_http_transport import rpc_result
from tests.umbod.mcp.test_public_group_membership import build_test_server
from umbod.config import AppConfig
from umbod.core.messaging import ChannelFeed
from umbod.core.messaging.subscription_grants import ChannelSubscriptionService
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.persistence import PersistenceRuntime
from umbod.core.system_settings.provider_group_mappings import ProviderGroupMapping, create_provider_group_mappings_service
from umbod.mcp.auth.group_scope import OneMcpGroup
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken

from .webhook_receiver import OTHER, Receiver, publish, receiver as receiver
from .wire import CHANNEL, CLAIM, GROUP, INBOX, ISSUER, Replica, http_client, poll, request

pytestmark = pytest.mark.asyncio

_TOPIC = ChannelFeed(channel_id="news")


async def test_signed_webhook_matches_poll_and_skips_prior_and_unrelated_changes(
    replica: Replica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with replica() as client:
        await receiver.started()
        await publish(persistence, "before")
        subscription = (await receiver.subscribe(client))["result"]
        await publish(persistence, "unrelated", OTHER)
        await publish(persistence, "after")
        page = (await poll(client, INBOX, {}, cursor=subscription["cursor"]))["result"]
        await receiver.send()
        verification, delivery = receiver.posts
        assert verification.body["type"] == "verification"
        assert verification.subscription_id == delivery.subscription_id == subscription["id"]
        event, = page["events"]
        assert event["data"]["event_type"] == "after"
        assert datetime.fromisoformat(delivery.body["timestamp"]) == datetime.fromisoformat(event["timestamp"])
        assert delivery.body == {**event, "timestamp": delivery.body["timestamp"], "cursor": delivery.body["cursor"]}
        assert (await poll(client, INBOX, {}, cursor=delivery.body["cursor"]))["result"]["events"] == []


@pytest.mark.parametrize("expired", [False, True])
async def test_cursor_subscription_replays_or_reports_age_gap(
    replica: Replica, persistence: PersistenceRuntime, receiver: Receiver, expired: bool,
) -> None:
    async with replica() as client:
        await receiver.started()
        cursor = (await poll(client, INBOX, {}))["result"]["cursor"]
        await publish(persistence, "replayed")
        options = {"maxAgeMs": 0} if expired else {}
        result = (await receiver.subscribe(client, cursor=cursor, **options))["result"]
        assert result["truncated"] is expired
        await receiver.send()
        assert [post.body["data"]["event_type"] for post in receiver.posts[1:]] == ([] if expired else ["replayed"])


async def test_refresh_keeps_pending_progress_and_other_principal_cannot_cancel_or_refresh(
    replica: Replica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with replica() as client:
        await receiver.started()
        owner = (await receiver.subscribe(client))["result"]
        await publish(persistence, "pending")
        assert (await receiver.cancel(client, "outsider"))["error"]["code"] == -32023
        other = (await receiver.subscribe(client, bearer="outsider"))["result"]
        assert owner["id"] != other["id"]
        refreshed = (await receiver.subscribe(client))["result"]
        assert refreshed["id"] == owner["id"]
        assert refreshed["cursor"] == owner["cursor"]
        await receiver.send()
        assert [post.subscription_id for post in receiver.posts[2:]] == [owner["id"]]
        assert (await receiver.cancel(client))["result"]["resultType"] == "complete"
        await publish(persistence, "cancelled")
        await publish(persistence, "other", OTHER)
        await receiver.send()
        assert [post.subscription_id for post in receiver.posts[2:]] == [owner["id"], other["id"]]


async def test_invalid_subscriptions_never_reach_receiver(
    replica: Replica, receiver: Receiver,
) -> None:
    async with replica() as client:
        await receiver.started()
        foreign = (await poll(client, INBOX, {}, bearer="outsider"))["result"]["cursor"]
        for options in ({"cursor": foreign}, {"arguments": {"private-setting": "credential"}}, {"maxAgeMs": True}):
            error = (await receiver.subscribe(client, **options))["error"]
            assert error["code"] == -32602
            assert all(value not in str(error) for value in (foreign, "private-setting", "credential", receiver.secret))
        assert (await receiver.subscribe(client, bearer="no-issuer"))["error"]["code"] == -32024
        assert (await receiver.cancel(client, "no-issuer"))["error"]["code"] == -32024
        assert receiver.posts == []


async def test_competing_senders_share_progress_and_deduplication_identity(
    replica: Replica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with replica() as first, replica() as second:
        senders = {await receiver.started(), await receiver.started()}
        assert len(senders) == 2
        subscription = (await receiver.subscribe(first))["result"]
        await publish(persistence, "pending")
        refreshed = (await receiver.subscribe(second))["result"]
        assert refreshed["id"] == subscription["id"]
        for sender in senders:
            sender.wake()
        assert {await receiver.started(), await receiver.started()} == senders
        deliveries = receiver.posts[1:]
        assert len({post.message_id for post in deliveries}) == 1
        assert {post.body["data"]["event_type"] for post in deliveries} == {"pending"}
        await receiver.send()
        assert receiver.posts[1:] == deliveries


async def test_expired_lease_stops_delivery(
    replica: Replica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with replica() as client:
        await receiver.started()
        result = (await receiver.subscribe(client, ttlMs=60000))["result"]
        assert datetime.fromisoformat(result["refreshBefore"]) == receiver.now + timedelta(minutes=1)
        await publish(persistence, "expired")
        await receiver.send()
        assert [post.body["type"] for post in receiver.posts] == ["verification"]


@pytest.mark.parametrize("url,status,code,attempts", [
    ("http://1.1.1.1/secret", 200, -32602, 0),
    ("https://127.0.0.1/secret", 200, -32027, 0),
    ("https://10.0.0.1/secret", 200, -32027, 0),
    ("https://1.1.1.1/secret", 302, -32027, 1),
    ("https://1.1.1.1/secret", 202, -32027, 1),
])
async def test_unsafe_or_unverified_receiver_never_activates(
    replica: Replica, persistence: PersistenceRuntime, receiver: Receiver, url: str, status: int, code: int, attempts: int,
) -> None:
    async with replica() as client:
        await receiver.started()
        receiver.url = url
        receiver.status = status
        error = (await receiver.subscribe(client))["error"]
        assert error["code"] == code
        assert receiver.secret not in str(error) and url not in str(error)
        await publish(persistence, "private")
        await receiver.send()
        assert [post.body["type"] for post in receiver.posts] == ["verification"] * attempts


async def _call(client: httpx2.AsyncClient, tool: str, **arguments: object) -> dict[str, Any]:
    response = await request(client, "tools/call", {"name": tool, "arguments": arguments}, **{"mcp-name": tool})
    return rpc_result(response)["structuredContent"]


async def test_filesystem_policy_outage_preserves_pending_delivery_and_disable_ends_subscription(
    replica: Replica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with replica() as client:
        await receiver.started()
        home = await _call(client, "filesystem_browse", operation="home")
        node = home["result"]["node"]["id"]
        name = "filesystem.directory.child_created"
        arguments = {"node_id": node}
        subscription = (await receiver.subscribe(client, name, arguments=arguments))["result"]
        created = await _call(client, "create_filesystem_file", parent_id=node, name="private",
                              metadata={"content_type": {}, "attributes": {}})
        await save_raw_settings(persistence.database, {"mcp_filesystem_enabled": "true"})
        renewal = await receiver.subscribe(client, name, arguments=arguments)
        assert renewal["error"]["code"] == -32603
        await receiver.send()
        assert [post.body["type"] for post in receiver.posts] == ["verification"]
        await save_raw_settings(persistence.database, {"mcp_filesystem_enabled": True})
        await receiver.send()
        _, delivered = receiver.posts
        assert delivered.subscription_id == subscription["id"]
        assert delivered.body["data"] == {"node_id": node, "child_id": created["id"]}
        await save_raw_settings(persistence.database, {"mcp_filesystem_enabled": False})
        await receiver.send()
        assert receiver.posts[-1].body["type"] == "terminated"
        assert receiver.posts[-1].body["error"]["code"] == -32024


@pytest.mark.parametrize("loss", ["expiry", "membership"])
async def test_retry_requires_unexpired_credentials_and_membership_in_selected_group(
    entra_settings: AppConfig, persistence: PersistenceRuntime, receiver: Receiver, monkeypatch: pytest.MonkeyPatch,
    loss: str,
) -> None:
    database = persistence.database
    grants = ChannelSubscriptionService(database)
    for group in (GROUP, "alternate"):
        await grants.grant(_TOPIC, await register_group_instance(database, group))
    mappings = create_provider_group_mappings_service(database)
    selected = ProviderGroupMapping(external_value="external", group_id=GROUP)
    alternate = ProviderGroupMapping(external_value="backup", group_id="alternate")
    await set_mappings(mappings, (selected, alternate))
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=(CLAIM,))
    server = await build_test_server(entra_settings, persistence, permissions)

    expires_at = int(receiver.now.timestamp()) + 600

    async def verify_token(value: str) -> AccessToken:
        return GroupScopedAccessToken(
            token=value, client_id="mcp-client", scopes=["read"], expires_at=expires_at,
            group_scope=OneMcpGroup(kind="one", group_id=GROUP),
            claims={"iss": ISSUER, "sub": "member", CLAIM: ["external", "backup"]},
        )

    monkeypatch.setattr(server.auth, "verify_token", verify_token)
    async with http_client(server, "member") as client:
        await receiver.started()
        result = (await receiver.subscribe(client, CHANNEL, arguments={"channel_id": _TOPIC.channel_id}))["result"]
        await publish(persistence, "pending", _TOPIC)
        receiver.status = 503
        await receiver.send()
        assert receiver.posts[-1].body["data"]["event_type"] == "pending"
        if loss == "membership":
            await set_mappings(mappings, (alternate,))
        else:
            monkeypatch.setattr("umbod.mcp.events.subscriber.time", lambda: expires_at + 1)
        receiver.status = 200
        await receiver.send()
        _, failed, terminated = receiver.posts
        assert failed.subscription_id == terminated.subscription_id == result["id"]
        assert terminated.body["type"] == "terminated"
        assert terminated.body["error"]["code"] == -32024
        assert "data" not in terminated.body
