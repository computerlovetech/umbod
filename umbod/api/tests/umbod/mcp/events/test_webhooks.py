import asyncio
from datetime import UTC, datetime, timedelta
from math import ceil
from time import time
from uuid import UUID

import pytest
import pytest_asyncio
from fastmcp.server.auth import AccessToken, TokenVerifier

from tests.support.explicit_group_grants import register_group_instance
from tests.support.provider_group_mappings import set_mappings
from tests.umbod.mcp.filesystem.conftest import caller_snapshot
from tests.support.system_settings import save_raw_settings
from umbod.config import AppConfig
from umbod.core.callers import AuthenticationProvenance
from umbod.core.filesystem import Principal, PrincipalType
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.filesystem.deletion import DeletionService
from umbod.core.messaging import ChannelFeed
from umbod.core.messaging.subscription_grants import ChannelSubscriptionService
from umbod.core.persistence import PersistenceRuntime
from umbod.core.system_settings.provider_group_mappings import ProviderGroupMapping, create_provider_group_mappings_service
from umbod.infrastructure import create_access_control_driver, create_filesystem_transactions
from umbod.mcp.auth.group_scope import OneMcpGroup
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken

from .webhook_receiver import OTHER, Receiver, publish
from .wire import (
    CHANNEL, CLAIM, DELIVERY_INTERVAL, GROUP, INBOX, ISSUER, Replica, WebhookReplica, call as _call, create_webhook_replica, poll, shared_directory,
)

pytestmark = pytest.mark.asyncio

_TOPIC = ChannelFeed(channel_id="news")


async def test_lifespan_starts_signed_webhook_delivery(
    event_settings: AppConfig, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with create_webhook_replica(event_settings, persistence, receiver.ssl_context, automatic=True) as (client, _):
        subscription = (await receiver.subscribe(client))["result"]
        await publish(persistence, "automatic")
        await receiver.wait_for_posts(2)
        assert receiver.tls_started.is_set()
        verification, delivery = receiver.posts
        assert verification.body["type"] == "verification"
        assert verification.subscription_id == delivery.subscription_id == subscription["id"]
        assert delivery.body["data"]["event_type"] == "automatic"


async def test_signed_webhook_matches_poll_and_skips_prior_and_unrelated_changes(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with manual_replica() as (client, events):
        await publish(persistence, "before")
        subscription = (await receiver.subscribe(client))["result"]
        await publish(persistence, "unrelated", OTHER)
        await publish(persistence, "after")
        page = (await poll(client, INBOX, {}, cursor=subscription["cursor"]))["result"]
        await events.deliver_webhooks()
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
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver, expired: bool,
) -> None:
    async with manual_replica() as (client, events):
        cursor = (await poll(client, INBOX, {}))["result"]["cursor"]
        await publish(persistence, "replayed")
        options = {"maxAgeMs": 0} if expired else {}
        result = (await receiver.subscribe(client, cursor=cursor, **options))["result"]
        assert result["truncated"] is expired
        await events.deliver_webhooks()
        assert [post.body["data"]["event_type"] for post in receiver.posts[1:]] == ([] if expired else ["replayed"])


async def test_refresh_keeps_pending_progress_and_other_principal_cannot_cancel_or_refresh(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with manual_replica() as (client, events):
        owner = (await receiver.subscribe(client))["result"]
        await publish(persistence, "pending")
        assert (await receiver.cancel(client, "outsider"))["error"]["code"] == -32023
        other = (await receiver.subscribe(client, bearer="outsider"))["result"]
        assert owner["id"] != other["id"]
        refreshed = (await receiver.subscribe(client))["result"]
        assert refreshed["id"] == owner["id"]
        assert refreshed["cursor"] == owner["cursor"]
        await events.deliver_webhooks()
        assert [post.subscription_id for post in receiver.posts[2:]] == [owner["id"]]
        assert (await receiver.cancel(client))["result"]["resultType"] == "complete"
        await publish(persistence, "cancelled")
        await publish(persistence, "other", OTHER)
        await events.deliver_webhooks()
        assert [post.subscription_id for post in receiver.posts[2:]] == [owner["id"], other["id"]]


async def test_invalid_subscriptions_never_reach_receiver(
    manual_replica: WebhookReplica, receiver: Receiver,
) -> None:
    async with manual_replica() as (client, _):
        foreign = (await poll(client, INBOX, {}, bearer="outsider"))["result"]["cursor"]
        for options in ({"cursor": foreign}, {"arguments": {"private-setting": "credential"}}, {"maxAgeMs": True}):
            error = (await receiver.subscribe(client, **options))["error"]
            assert error["code"] == -32602
            assert all(value not in str(error) for value in (foreign, "private-setting", "credential", receiver.secret))
        assert (await receiver.subscribe(client, bearer="no-issuer"))["error"]["code"] == -32024
        assert (await receiver.cancel(client, "no-issuer"))["error"]["code"] == -32024
        assert receiver.attempts == []


async def test_competing_senders_share_progress_and_deduplication_identity(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with manual_replica() as (first, one), manual_replica() as (second, two):
        assert one is not two
        subscription = (await receiver.subscribe(first))["result"]
        await publish(persistence, "pending")
        refreshed = (await receiver.subscribe(second))["result"]
        assert refreshed["id"] == subscription["id"]
        await asyncio.gather(one.deliver_webhooks(), two.deliver_webhooks())
        deliveries = receiver.posts[1:]
        assert deliveries
        assert {post.subscription_id for post in deliveries} == {subscription["id"]}
        assert len({post.message_id for post in deliveries}) == 1
        assert {post.body["data"]["event_type"] for post in deliveries} == {"pending"}
        await asyncio.gather(one.deliver_webhooks(), two.deliver_webhooks())
        assert receiver.posts[1:] == deliveries


async def test_expired_lease_stops_delivery(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with manual_replica() as (client, events):
        ttl_ms = 250
        ttl = timedelta(milliseconds=ttl_ms)
        start = datetime.now(UTC)
        result = (await receiver.subscribe(client, ttlMs=ttl_ms))["result"]
        deadline = datetime.fromisoformat(result["refreshBefore"])
        assert start + ttl <= deadline <= datetime.now(UTC) + ttl
        await publish(persistence, "expired")
        await asyncio.sleep((deadline - datetime.now(UTC)).total_seconds())
        await events.deliver_webhooks()
        assert [post.body["type"] for post in receiver.posts] == ["verification"]


async def test_default_delivery_rejects_unsafe_addresses(replica: Replica, receiver: Receiver) -> None:
    async with replica() as client:
        client.headers["user-agent"] = "ChatGPT/1"
        for url, code in (
            (receiver.url.replace("https:", "http:"), -32602),
            (receiver.url, -32015),
            ("https://10.0.0.1/secret", -32015),
        ):
            error = (await receiver.subscribe(client, delivery={
                "mode": "webhook", "url": url, "secret": receiver.secret,
            }))["error"]
            assert error["code"] == code
            assert receiver.secret not in str(error) and url not in str(error)
        assert not receiver.tls_started.is_set()
        assert receiver.attempts == []


@pytest.mark.parametrize("status", [302, 202])
async def test_unverified_receiver_never_activates(
    native_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver, status: int,
) -> None:
    async with native_replica() as (client, events):
        receiver.status = status
        error = (await receiver.subscribe(client))["error"]
        assert error["code"] == -32027
        assert receiver.secret not in str(error) and receiver.url not in str(error)
        await publish(persistence, "private")
        await events.deliver_webhooks()
        assert len(receiver.attempts) == 1
        assert [post.body["type"] for post in receiver.posts] == ["verification"]


@pytest_asyncio.fixture
async def shared_parent(persistence: PersistenceRuntime) -> str:
    await register_group_instance(persistence.database, GROUP)
    await set_mappings(create_provider_group_mappings_service(persistence.database), (
        ProviderGroupMapping(external_value="external", group_id=GROUP),
    ))
    return await shared_directory(persistence)


async def test_signed_removal_delivery_filters_deleted_children_without_recursive_access(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver, shared_parent: str,
) -> None:
    owner = caller_snapshot("member", ISSUER, (GROUP,), AuthenticationProvenance.UPSTREAM_VERIFIED)
    deletion = DeletionService(VerifiedIdentityResolver(), create_filesystem_transactions(database=persistence.database))
    metadata = {"content_type": {}, "attributes": {}}
    async with manual_replica() as (client, events):
        folder = await _call(client, "create_filesystem_directory", parent_id=shared_parent, name="watched",
                             metadata=metadata, inheritance="independent")
        arguments = {"node_id": folder["id"]}
        await _call(client, "filesystem_share", **arguments, group_id=GROUP,
                    permissions=["discover", "read"], recursive=False)
        name = "filesystem.directory.child_removed"
        subscription = (await receiver.subscribe(client, name, arguments=arguments, bearer="watcher"))["result"]
        hidden = await _call(client, "create_filesystem_file", parent_id=folder["id"], name="hidden", metadata=metadata)
        await deletion.delete_file(owner, UUID(hidden["id"]), expected_revision=hidden["revision"])
        await events.deliver_webhooks()
        assert [post.body["type"] for post in receiver.posts] == ["verification"]
        await _call(client, "filesystem_share", **arguments, group_id=GROUP,
                    permissions=["discover", "read"], recursive=True)
        visible = await _call(client, "create_filesystem_file", parent_id=folder["id"], name="visible", metadata=metadata)
        await deletion.delete_file(owner, UUID(visible["id"]), expected_revision=visible["revision"])
        await events.deliver_webhooks()
        _, delivered = receiver.posts
        assert delivered.subscription_id == subscription["id"]
        assert delivered.body["data"] == {**arguments, "child_id": visible["id"]}


async def test_signed_directory_delivery_skips_hidden_children_and_rechecks_revoked_retries(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver, shared_parent: str,
) -> None:
    parent = shared_parent
    arguments = {"node_id": parent}
    metadata = {"content_type": {}, "attributes": {}}
    name = "filesystem.directory.child_created"
    async with manual_replica() as (client, events):
        subscription = (await receiver.subscribe(client, name, arguments=arguments, bearer="watcher"))["result"]
        start = (await poll(client, name, arguments, bearer="watcher"))["result"]["cursor"]
        protected = {"parent_id": parent, "metadata": metadata, "inheritance": "independent"}
        await _call(client, "create_filesystem_directory", name="hidden", **protected)
        folder = await _call(client, "create_filesystem_directory", name="temporary", **protected)
        await _call(client, "filesystem_share", node_id=folder["id"], group_id=GROUP,
                    permissions=["discover", "read"], recursive=True)
        receiver.status = 503
        await events.deliver_webhooks()
        _, failed = receiver.posts
        assert failed.body["data"] == {**arguments, "child_id": folder["id"]}
        await create_access_control_driver(database=persistence.database).remove_grant(
            UUID(folder["id"]), Principal(type=PrincipalType.GROUP, issuer=ISSUER, id=GROUP),
        )
        filtered = (await poll(client, name, arguments, bearer="watcher", cursor=start))["result"]
        assert filtered["events"] == []
        assert filtered["cursor"] != start
        sibling = await _call(client, "create_filesystem_file", parent_id=parent, name="visible", metadata=metadata)
        receiver.status = 200
        await asyncio.sleep(DELIVERY_INTERVAL)
        await events.deliver_webhooks()
        _, _, delivered = receiver.posts
        assert delivered.subscription_id == subscription["id"]
        assert delivered.body["data"] == {**arguments, "child_id": sibling["id"]}


async def test_filesystem_policy_outage_preserves_pending_delivery_and_disable_ends_subscription(
    manual_replica: WebhookReplica, persistence: PersistenceRuntime, receiver: Receiver,
) -> None:
    async with manual_replica() as (client, events):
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
        await events.deliver_webhooks()
        assert [post.body["type"] for post in receiver.posts] == ["verification"]
        await save_raw_settings(persistence.database, {"mcp_filesystem_enabled": True})
        await events.deliver_webhooks()
        _, delivered = receiver.posts
        assert delivered.subscription_id == subscription["id"]
        assert delivered.body["data"] == {"node_id": node, "child_id": created["id"]}
        await save_raw_settings(persistence.database, {"mcp_filesystem_enabled": False})
        await events.deliver_webhooks()
        assert len(receiver.posts) == 3
        assert receiver.posts[-1].body["type"] == "terminated"
        assert receiver.posts[-1].body["error"]["code"] == -32024


class GroupVerifier(TokenVerifier):
    def __init__(self, lifetime: int) -> None:
        super().__init__()
        self.lifetime = lifetime

    async def verify_token(self, token: str) -> AccessToken:
        self.expires_at = ceil(time()) + self.lifetime
        return GroupScopedAccessToken(
            token=token, client_id="mcp-client", scopes=["read"], expires_at=self.expires_at,
            group_scope=OneMcpGroup(kind="one", group_id=GROUP),
            claims={"iss": ISSUER, "sub": "member", CLAIM: ["external", "backup"]},
        )


@pytest.mark.parametrize("loss", ["expiry", "membership"])
async def test_retry_requires_unexpired_credentials_and_membership_in_selected_group(
    event_settings: AppConfig, persistence: PersistenceRuntime, receiver: Receiver, loss: str,
) -> None:
    database = persistence.database
    grants = ChannelSubscriptionService(database)
    for group in (GROUP, "alternate"):
        await grants.grant(_TOPIC, await register_group_instance(database, group))
    mappings = create_provider_group_mappings_service(database)
    selected = ProviderGroupMapping(external_value="external", group_id=GROUP)
    alternate = ProviderGroupMapping(external_value="backup", group_id="alternate")
    await set_mappings(mappings, (selected, alternate))
    verifier = GroupVerifier(lifetime=2 if loss == "expiry" else 600)
    async with create_webhook_replica(
        event_settings, persistence, receiver.ssl_context, verifier=verifier,
    ) as (client, events):
        result = (await receiver.subscribe(client, CHANNEL, arguments={"channel_id": _TOPIC.channel_id}))["result"]
        await publish(persistence, "pending", _TOPIC)
        receiver.status = 503
        await events.deliver_webhooks()
        assert receiver.posts[-1].body["data"]["event_type"] == "pending"
        if loss == "membership":
            await set_mappings(mappings, (alternate,))
        else:
            await asyncio.sleep(verifier.expires_at - time())
        receiver.status = 200
        await asyncio.sleep(DELIVERY_INTERVAL)
        await events.deliver_webhooks()
        _, failed, terminated = receiver.posts
        assert failed.subscription_id == terminated.subscription_id == result["id"]
        assert terminated.body["type"] == "terminated"
        assert terminated.body["error"]["code"] == -32024
        assert "data" not in terminated.body
