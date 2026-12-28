from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    CallerSnapshot,
    DeclaredIssuer,
    GroupMembership,
    SubjectIdentity,
)
from umbod.core.identity_directory.models import IdentityObservation, new_user
from umbod.core.identity_directory.schema import USER_TABLE, DirectoryKey, UserRecord
from umbod.core.identity_directory.store import identity_key
from umbod.core.messaging import (
    ChannelFeed,
    DatabaseRoutedEventStream,
    EventDestination,
    EventUser,
    PrivateInbox,
    PublishRoutedEvent,
    RoutedEvent,
    SharedUserFeed,
    SubscriptionGrant,
    SubscriptionGrantService,
    UserEventOrigin,
)
from umbod.core.messaging.event_cursor import InvalidCursor
from umbod.core.messaging.event_reader import EventOccurrence, EventReader, JournalReader
from umbod.core.messaging.event_service import EventAccessDenied, EventPage, EventService
from umbod.core.messaging.routed_declarations import ROUTED_EVENTS, ChannelArguments
from umbod.core.messaging.routed_provider import (
    RoutedDelivery,
    RoutedEventProvider,
    RoutedKind,
    RoutedSubscription,
)
from umbod.core.messaging.subscription_grants import ChannelSubscriptionService
from umbod.core.persistence import Database, TransactionMode, UpsertCommand


pytestmark = pytest.mark.asyncio
_KEY = "routed-test-key"
_VIEWER = EventUser(issuer="issuer", subject="viewer")
_PUBLISHER = EventUser(issuer="issuer", subject="publisher")
_CHANNEL = ChannelFeed(channel_id="Team:one")
_INBOX = RoutedSubscription(RoutedKind.INBOX)
_MESSAGES = RoutedSubscription(RoutedKind.CHANNEL, _CHANNEL.channel_id)
_FEED = RoutedSubscription(RoutedKind.FEED, "publisher-id")


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


def _snapshot(user: EventUser, *groups: str) -> CallerSnapshot:
    return CallerSnapshot(
        caller=CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(
                issuer=DeclaredIssuer(value=user.issuer), subject=user.subject
            ),
        ),
        groups=GroupMembership(group_ids=groups),
    )


_MEMBER = _snapshot(_VIEWER, "team")


async def _poll(
    database: Database,
    request: RoutedSubscription,
    cursor: str | None = None,
    *,
    caller: CallerSnapshot = _MEMBER,
) -> EventPage[RoutedDelivery]:
    return await EventService(database, _KEY).poll(
        RoutedEventProvider(_KEY), caller, request, cursor=cursor
    )


def _publication(*destinations: EventDestination) -> PublishRoutedEvent:
    return PublishRoutedEvent(
        event=RoutedEvent(
            event_type="message.sent",
            occurred_at=datetime(2025, 1, 1, tzinfo=UTC),
            origin=UserEventOrigin(user=_PUBLISHER),
            payload={"body": {"text": "hello"}},
        ),
        destinations=frozenset(destinations),
    )


async def _observe(database: Database, user: EventUser, identifier: str) -> None:
    record = new_user(
        IdentityObservation(
            issuer=user.issuer,
            subject=user.subject,
            claim="groups",
            groups=(),
            name=user.subject,
            email="",
            email_verification="unknown",
            observed_at=datetime.now(UTC),
        )
    ).model_copy(update={"user_id": identifier})
    key = identity_key(user.issuer, user.subject)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(
            USER_TABLE,
            UpsertCommand(
                key=DirectoryKey(key=key),
                row=UserRecord(key=key, issuer=user.issuer, payload=record),
            ),
        )


@pytest.mark.parametrize(
    ("request_data", "raw", "destination"),
    [
        (_INBOX, {}, PrivateInbox(user=_VIEWER)),
        (_MESSAGES, {"channel_id": _CHANNEL.channel_id}, _CHANNEL),
        (_FEED, {"publisher_id": "publisher-id"}, SharedUserFeed(publisher=_PUBLISHER)),
    ],
)
async def test_public_reader_replays_only_the_authorized_destination(
    database: Database, request_data: RoutedSubscription, raw: dict[str, str], destination: EventDestination,
) -> None:
    if isinstance(destination, ChannelFeed):
        group = await register_group_instance(database, "team")
        await ChannelSubscriptionService(database).grant(destination, group)
    if isinstance(destination, SharedUserFeed):
        await _observe(database, _PUBLISHER, "publisher-id")
        group = await register_group_instance(database, "team")
        grants = SubscriptionGrantService(database, _VIEWER.issuer)
        await grants.grant(_snapshot(_PUBLISHER), SubscriptionGrant(feed=destination, recipient=group))

    reader: EventReader[RoutedSubscription, RoutedDelivery] = JournalReader(
        EventService(database, _KEY), RoutedEventProvider(_KEY)
    )
    event = next(event for event in ROUTED_EVENTS if event.name == request_data.kind)
    arguments = event.arguments.model_validate(raw)
    start = await reader.read(_MEMBER, event, arguments)
    assert not start.changes
    stream = DatabaseRoutedEventStream(database)
    await stream.publish(_publication(PrivateInbox(user=_PUBLISHER)))
    publication = _publication(destination)
    await stream.publish(publication)
    (delivery,) = (await _poll(database, request_data, start.cursor)).changes
    page = await reader.read(_MEMBER, event, arguments, cursor=start.cursor)
    assert page.changes == (
        EventOccurrence(
            delivery.event_id,
            publication.event.occurred_at,
            event.payload(event_type="message.sent", payload={"body": {"text": "hello"}}),
        ),
    )
    if not isinstance(destination, PrivateInbox):
        with pytest.raises(EventAccessDenied):
            await reader.read(_snapshot(_VIEWER), event, arguments, cursor=start.cursor)


async def test_inbox_rejects_another_subscriptions_arguments_and_cursor(database: Database) -> None:
    inbox, channel, _ = ROUTED_EVENTS
    reader = JournalReader(EventService(database, _KEY), RoutedEventProvider(_KEY))
    with pytest.raises(ValueError, match="Invalid event arguments"):
        await reader.read(_MEMBER, inbox, ChannelArguments(channel_id="team"))
    start = await reader.read(_MEMBER, inbox, inbox.arguments.model_validate({}))
    group = await register_group_instance(database, "team")
    await ChannelSubscriptionService(database).grant(_CHANNEL, group)
    with pytest.raises(InvalidCursor):
        await reader.read(_MEMBER, channel, ChannelArguments(channel_id=_CHANNEL.channel_id), cursor=start.cursor)


async def test_fanout_is_bound_to_the_addressed_identity_and_exact_channel(
    database: Database,
) -> None:
    other = _snapshot(EventUser(issuer="other", subject=_VIEWER.subject))
    inbox = await _poll(database, _INBOX)
    other_inbox = await _poll(database, _INBOX, caller=other)
    group = await register_group_instance(database, "team")
    with pytest.raises(EventAccessDenied):
        await _poll(database, _MESSAGES)
    await ChannelSubscriptionService(database).grant(_CHANNEL, group)
    channel = await _poll(database, _MESSAGES)
    publication = _publication(PrivateInbox(user=_VIEWER), _CHANNEL)
    await DatabaseRoutedEventStream(database).publish(publication)
    personal = await _poll(database, _INBOX, inbox.cursor)
    shared = await _poll(database, _MESSAGES, channel.cursor)
    for page in (personal, shared):
        (delivery,) = page.changes
        assert delivery == RoutedDelivery(
            delivery.event_id,
            publication.event.occurred_at,
            "message.sent",
            {"body": {"text": "hello"}},
        )
        assert not page.truncated and not page.has_more
    assert personal.changes[0].event_id != shared.changes[0].event_id
    assert (
        await _poll(database, _INBOX, other_inbox.cursor, caller=other)
    ).changes == ()
    with pytest.raises(InvalidCursor):
        await _poll(database, _INBOX, inbox.cursor, caller=other)
    with pytest.raises(InvalidCursor):
        await _poll(database, _MESSAGES, inbox.cursor)
    with pytest.raises(EventAccessDenied):
        await _poll(database, _MESSAGES, channel.cursor, caller=_snapshot(_VIEWER))
    with pytest.raises(EventAccessDenied):
        await _poll(database, RoutedSubscription(RoutedKind.CHANNEL, "team:one"))


@pytest.mark.parametrize(
    "subscription",
    [
        RoutedSubscription(RoutedKind.INBOX, "viewer"),
        RoutedSubscription(RoutedKind.CHANNEL),
        RoutedSubscription(RoutedKind.CHANNEL, " "),
        RoutedSubscription(RoutedKind.FEED),
        RoutedSubscription(RoutedKind.FEED, "x" * 201),
    ],
)
async def test_invalid_target_cannot_open_a_subscription(
    database: Database, subscription: RoutedSubscription
) -> None:
    with pytest.raises(
        ValueError, match=r"Invalid routed event target|validation error"
    ):
        await _poll(database, subscription)


async def test_inbox_requires_upstream_verification(database: Database) -> None:
    local = _MEMBER.model_copy(
        update={
            "caller": _MEMBER.caller.model_copy(
                update={"authentication": AuthenticationProvenance.LOCAL_SIMULATION}
            )
        }
    )
    with pytest.raises(EventAccessDenied):
        await _poll(database, _INBOX, caller=local)


async def test_feed_requires_same_issuer_observation_and_assignment(
    database: Database,
) -> None:
    await _observe(
        database, EventUser(issuer="other", subject="publisher"), "foreign-id"
    )
    await _observe(database, _PUBLISHER, "publisher-id")
    for target in ("foreign-id", "publisher-id", "missing"):
        with pytest.raises(EventAccessDenied):
            await _poll(database, RoutedSubscription(RoutedKind.FEED, target))
    await _observe(database, _VIEWER, "viewer-id")
    grants = SubscriptionGrantService(database, _VIEWER.issuer)
    feed = SharedUserFeed(publisher=_PUBLISHER)
    assignment = SubscriptionGrant(feed=feed, recipient="viewer-id")
    await grants.grant(_snapshot(_PUBLISHER), assignment)
    with pytest.raises(EventAccessDenied):
        await _poll(database, RoutedSubscription(RoutedKind.FEED, _PUBLISHER.subject))
    start = await _poll(database, _FEED)
    publisher = DatabaseRoutedEventStream(database)
    await publisher.publish(_publication(PrivateInbox(user=_VIEWER)))
    unrelated = await _poll(database, _FEED, start.cursor)
    assert not unrelated.changes and not unrelated.has_more and not unrelated.truncated
    await publisher.publish(_publication(feed))
    (delivery,) = (await _poll(database, _FEED, start.cursor)).changes
    assert delivery.event_type == "message.sent"
    await grants.revoke(_snapshot(_PUBLISHER), assignment)
    with pytest.raises(EventAccessDenied):
        await _poll(database, _FEED, start.cursor)


async def test_remapped_publisher_cannot_resume_even_with_a_current_group_grant(
    database: Database,
) -> None:
    replacement = EventUser(issuer=_PUBLISHER.issuer, subject="replacement")
    group = await register_group_instance(database, "team")
    grants = SubscriptionGrantService(database, _VIEWER.issuer)
    for owner in (_PUBLISHER, replacement):
        await grants.grant(
            _snapshot(owner),
            SubscriptionGrant(feed=SharedUserFeed(publisher=owner), recipient=group),
        )
    await _observe(database, _PUBLISHER, "publisher-id")
    start = await _poll(database, _FEED)
    await _observe(database, _PUBLISHER, "changed-id")
    with pytest.raises(EventAccessDenied):
        await _poll(database, _FEED, start.cursor)
    with pytest.raises(InvalidCursor):
        await _poll(
            database, RoutedSubscription(RoutedKind.FEED, "changed-id"), start.cursor
        )
    await _observe(database, replacement, "publisher-id")
    with pytest.raises(InvalidCursor):
        await _poll(database, _FEED, start.cursor)
