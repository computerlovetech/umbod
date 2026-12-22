from datetime import UTC, datetime

import pytest
from jsonschema import Draft202012Validator

from tests.support.explicit_group_grants import register_group_instance
from tests.support.provider_group_mappings import set_mappings
from tests.umbod.mcp.test_http_transport import rpc_result
from umbod.core.callers import (
    AuthenticationProvenance, CallerContext, CallerSnapshot, DeclaredIssuer, GroupMembership, SubjectIdentity,
)
from umbod.core.groups import GroupInstance
from umbod.core.identity_directory.models import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.identity_directory.user_models import SubjectUsersLookup
from umbod.core.messaging import (
    ChannelFeed, DatabaseRoutedEventStream, EventUser, PrivateInbox, PublishRoutedEvent, RoutedEvent, SharedUserFeed,
    SubscriptionGrant, SubscriptionGrantService, UserEventOrigin,
)
from umbod.core.messaging.subscription_grants import ChannelSubscriptionService
from umbod.core.persistence import PersistenceRuntime
from umbod.core.system_settings.provider_group_mappings import ProviderGroupMapping, create_provider_group_mappings_service

from .wire import Replica, CHANNEL, CLAIM, FEED, GROUP, INBOX, ISSUER, request, poll


async def _observe(runtime: PersistenceRuntime, subject: str, issuer: str = ISSUER) -> str:
    directory = DatabaseIdentityDirectory(runtime.database)
    await directory.observe(IdentityObservation(
        issuer=issuer, subject=subject, claim=CLAIM, groups=(), name=subject, email="",
        email_verification="unknown", observed_at=datetime.now(UTC),
    ))
    user, = await directory.find_subject_users(SubjectUsersLookup(issuer=issuer, subjects=frozenset({subject})))
    return user.user_id


_PUBLISHER = EventUser(issuer=ISSUER, subject="publisher")
_MEMBER = EventUser(issuer=ISSUER, subject="member")
_TOPIC = ChannelFeed(channel_id="news")
_SHARED = SharedUserFeed(publisher=_PUBLISHER)
_MESSAGE = RoutedEvent(
    origin=UserEventOrigin(user=_PUBLISHER), event_type="notice", payload={"items": [1, None, {"a": True}]},
    occurred_at=datetime(2026, 8, 1, tzinfo=UTC),
)


async def _authorize(persistence: PersistenceRuntime) -> tuple[GroupInstance, CallerSnapshot, SubscriptionGrant]:
    database = persistence.database
    group = await register_group_instance(database, GROUP)
    mappings = create_provider_group_mappings_service(database)
    await set_mappings(mappings, (ProviderGroupMapping(external_value="external", group_id=GROUP),))
    await ChannelSubscriptionService(database).grant(_TOPIC, group)
    owner = CallerSnapshot(
        caller=CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value=ISSUER), subject=_PUBLISHER.subject),
        ),
        groups=GroupMembership(group_ids=()),
    )
    grant = SubscriptionGrant(feed=_SHARED, recipient=await _observe(persistence, _MEMBER.subject))
    await SubscriptionGrantService(database, ISSUER).grant(owner, grant)
    return group, owner, grant


@pytest.mark.asyncio
async def test_revocation_denies_saved_channel_and_feed_cursors_and_regrant_skips_the_gap(replica: Replica, persistence: PersistenceRuntime) -> None:
    group, owner, grant = await _authorize(persistence)
    channel = {"channel_id": _TOPIC.channel_id}
    feed = {"publisher_id": await _observe(persistence, _PUBLISHER.subject)}
    async with replica() as client:
        channel_cursor = (await poll(client, CHANNEL, channel))["result"]["cursor"]
        feed_cursor = (await poll(client, FEED, feed))["result"]["cursor"]
        await ChannelSubscriptionService(persistence.database).revoke(_TOPIC, group)
        await SubscriptionGrantService(persistence.database, ISSUER).revoke(owner, grant)
        subscriptions = ((CHANNEL, channel, channel_cursor), (FEED, feed, feed_cursor))
        for name, arguments, cursor in subscriptions:
            denied = await poll(client, name, arguments, cursor=cursor)
            assert denied["error"]["code"] == -32024
            assert "result" not in denied

        stream = DatabaseRoutedEventStream(persistence.database)
        destinations = frozenset({_TOPIC, _SHARED})
        gap = _MESSAGE.model_copy(update={"event_type": "during_revocation"})
        await stream.publish(PublishRoutedEvent(event=gap, destinations=destinations))
        await ChannelSubscriptionService(persistence.database).grant(_TOPIC, group)
        await SubscriptionGrantService(persistence.database, ISSUER).grant(owner, grant)
        await stream.publish(PublishRoutedEvent(event=_MESSAGE, destinations=destinations))
        for name, arguments, cursor in subscriptions:
            resumed = await poll(client, name, arguments, cursor=cursor)
            event, = resumed["result"]["events"]
            assert event["name"] == name
            assert event["data"]["event_type"] == _MESSAGE.event_type


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [INBOX, CHANNEL, FEED])
async def test_routed_fanout_has_only_addressed_payload_and_retries_across_replicas(
    name: str, replica: Replica, persistence: PersistenceRuntime,
) -> None:
    await _authorize(persistence)
    arguments = {
        INBOX: {}, CHANNEL: {"channel_id": _TOPIC.channel_id},
        FEED: {"publisher_id": await _observe(persistence, _PUBLISHER.subject)},
    }[name]
    async with replica() as client:
        catalogue = rpc_result(await request(client, "events/list", {}))
        contract = next(event for event in catalogue["events"] if event["name"] == name)
        Draft202012Validator(contract["inputSchema"]).validate(arguments)
        cursor = (await poll(client, name, arguments, cursor=None))["result"]["cursor"]
        await DatabaseRoutedEventStream(persistence.database).publish(PublishRoutedEvent(
            event=_MESSAGE, destinations=frozenset({PrivateInbox(user=_MEMBER), _TOPIC, _SHARED}),
        ))
        page = (await poll(client, name, arguments, cursor=cursor))["result"]
        event, = page["events"]
        assert event["eventId"] and not event["eventId"].isdecimal()
        assert event == {
            "eventId": event["eventId"], "name": name, "timestamp": _MESSAGE.occurred_at.isoformat(),
            "data": {"event_type": _MESSAGE.event_type, "payload": _MESSAGE.payload},
        }
        Draft202012Validator(contract["payloadSchema"]).validate(event["data"])
        async with replica() as other:
            retry = (await poll(other, name, arguments, cursor=cursor))["result"]
            assert retry["events"] == [event]
            assert retry["cursor"] != page["cursor"]


@pytest.mark.asyncio
async def test_inbox_is_bound_to_issuer_and_subject(replica: Replica, persistence: PersistenceRuntime) -> None:
    async with replica() as client:
        client.headers["authorization"] = "Bearer foreign"
        start = (await poll(client, INBOX, {}))["result"]["cursor"]
        await DatabaseRoutedEventStream(persistence.database).publish(PublishRoutedEvent(
            event=_MESSAGE, destinations=frozenset({PrivateInbox(user=_MEMBER)}),
        ))
        assert (await poll(client, INBOX, {}, cursor=start))["result"]["events"] == []
        client.headers["authorization"] = "Bearer member"
        assert (await poll(client, INBOX, {}, cursor=start))["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_inaccessible_destinations_cannot_be_distinguished(replica: Replica, persistence: PersistenceRuntime) -> None:
    async with replica() as client:
        for name, arguments in (
            (CHANNEL, {"channel_id": "secret"}),
            (FEED, {"publisher_id": "secret"}),
            (FEED, {"publisher_id": await _observe(persistence, "publisher")}),
            (FEED, {"publisher_id": await _observe(persistence, "publisher", "https://other.example")}),
        ):
            error = (await poll(client, name, arguments))["error"]
            assert error["code"] == -32024 and error["message"] == "Forbidden"
            assert not any(value in str(error) for value in arguments.values())
