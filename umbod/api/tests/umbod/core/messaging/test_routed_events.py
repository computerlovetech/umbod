from collections.abc import AsyncIterator
from datetime import datetime, timezone
from hashlib import sha256

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.groups import delete_group
from umbod.core.callers.models import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
    UnavailableIssuer,
)
from umbod.core.groups.models import GroupInstance, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.messaging import (
    ChannelFeed,
    ChannelGroupGrant,
    DatabaseRoutedEventStream,
    EventDestination,
    PrivateInbox,
    PublishRoutedEvent,
    ReadRoutedEvents,
    RoutedEvent,
    RoutedEventOccurrence,
    RoutedEventPage,
    RoutedEventReadDenied,
    RoutedEventReader,
    RoutedEventStream,
    SharedFeedGrant,
    SharedUserFeed,
    EventUser,
    UserEventOrigin,
)
from umbod.core.messaging.stores.routed_schema import (
    DELIVERY_POSITION,
    DELIVERY_TABLE,
    HEAD_TABLE,
    OCCURRENCE_POSITION,
    OCCURRENCE_TABLE,
    DeliveryRecord,
    OccurrenceRecord,
    RoutedHeadRecord,
)
from umbod.core.persistence import (
    AllFields,
    Database,
    Equals,
    GeneratedIntegerKeyInsertCommand,
    InsertCommand,
    Query,
    TransactionMode,
    Unordered,
)

_ALICE = EventUser(issuer="issuer", subject="alice")
_BOB = EventUser(issuer="issuer", subject="bob")
_INBOX = PrivateInbox(user=_ALICE)
_SHARED = SharedUserFeed(publisher=_ALICE)
_CHANNEL = ChannelFeed(channel_id="operations")


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


def _reader(
    user: EventUser,
    snapshot_position: int,
    groups: tuple[GroupInstance, ...] = (),
    channel_grants: tuple[ChannelGroupGrant, ...] = (),
    shared_grants: tuple[SharedFeedGrant, ...] = (),
) -> RoutedEventReader:
    return RoutedEventReader(
        caller=CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(
                issuer=DeclaredIssuer(value=user.issuer), subject=user.subject
            ),
        ),
        authorized_group_instances=frozenset(groups),
        grant_snapshot_position=snapshot_position,
        active_channel_grants=frozenset(channel_grants),
        active_shared_feed_grants=frozenset(shared_grants),
    )


def _request(
    destination: EventDestination, after_position: int = 0, limit: int = 10
) -> ReadRoutedEvents:
    return ReadRoutedEvents(
        destination=destination, after_position=after_position, limit=limit
    )


def _event(origin_user: EventUser = _ALICE) -> RoutedEvent:
    return RoutedEvent(
        event_type="tool.completed",
        occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        origin=UserEventOrigin(user=origin_user),
        payload={"success": True},
    )


async def _group(database: Database, group_id: str) -> GroupInstance:
    await create_group_management(database).register_group(
        RegisterGroup(group_id=group_id)
    )
    group = await DatabaseGroupInstanceLookup(database).find_group_instance(group_id)
    assert group is not None
    return group


@pytest.mark.asyncio
async def test_routed_reads_and_new_deliveries_preserve_legacy_keys_and_head(
    database: Database,
) -> None:
    keys = (
        "WyJwcml2YXRlX2luYm94IiwiaXNzdWVyIiwiYWxpY2UiXQ==",
        "WyJjaGFubmVsIiwib3BlcmF0aW9ucyJd",
        "WyJzaGFyZWRfdXNlcl9mZWVkIiwiaXNzdWVyIiwiYWxpY2UiXQ==",
    )
    stream = DatabaseRoutedEventStream(database)
    group = await _group(database, "ops")
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        position = await session.insert_generated_integer_key(
            OCCURRENCE_TABLE,
            GeneratedIntegerKeyInsertCommand(
                OccurrenceRecord(position=0, document=_event().model_dump_json()),
                OCCURRENCE_POSITION,
            ),
        )
        for key in keys:
            await session.insert(
                DELIVERY_TABLE,
                InsertCommand(
                    row=DeliveryRecord(
                        destination=key,
                        destination_digest=sha256(key.encode("ascii")).hexdigest(),
                        position=position,
                    )
                ),
            )
        await session.insert(
            HEAD_TABLE,
            InsertCommand(row=RoutedHeadRecord(stream="routed", position=position)),
        )
    assert await stream.current_position() == position
    reader = _reader(
        _ALICE,
        position,
        (group,),
        (ChannelGroupGrant(channel=_CHANNEL, group=group, after_position=0),),
        (SharedFeedGrant(feed=_SHARED, follower=_ALICE, after_position=0),),
    )
    for destination in (_INBOX, _CHANNEL, _SHARED):
        assert await stream.read(reader, _request(destination)) == RoutedEventPage(
            events=(RoutedEventOccurrence(position=position, event=_event()),)
        )
    published = await stream.publish(
        PublishRoutedEvent.model_validate(
            {"event": _event(), "destinations": [_INBOX, _CHANNEL, _SHARED, _INBOX]}
        )
    )
    async with database.read_session() as snapshot:
        deliveries = await snapshot.find_many(
            DELIVERY_TABLE,
            Query(
                Equals(DELIVERY_POSITION, published.position), AllFields(), Unordered()
            ),
        )
    assert len(deliveries) == len(keys)
    assert {(row.destination, row.destination_digest) for row in deliveries} == {
        (key, sha256(key.encode("ascii")).hexdigest()) for key in keys
    }


@pytest.mark.asyncio
async def test_publish_fans_out_one_occurrence_to_each_unique_destination(
    database: Database,
) -> None:
    stream: RoutedEventStream = DatabaseRoutedEventStream(database)
    group = await _group(database, "ops")
    command = PublishRoutedEvent.model_validate(
        {"event": _event(), "destinations": [_CHANNEL, _INBOX, _CHANNEL]}
    )
    occurrence = await stream.publish(command)
    reader = _reader(
        _ALICE,
        occurrence.position,
        (group,),
        (ChannelGroupGrant(channel=_CHANNEL, group=group, after_position=0),),
    )

    assert await stream.read(reader, _request(_INBOX)) == RoutedEventPage(
        events=(occurrence,)
    )
    assert await stream.read(reader, _request(_CHANNEL)) == RoutedEventPage(
        events=(occurrence,)
    )


@pytest.mark.asyncio
async def test_channel_grant_only_delivers_events_after_its_start_and_denies_when_removed(
    database: Database,
) -> None:
    stream: RoutedEventStream = DatabaseRoutedEventStream(database)
    group = await _group(database, "ops")
    command = PublishRoutedEvent(event=_event(), destinations=frozenset({_CHANNEL}))
    await stream.publish(command)
    grant = ChannelGroupGrant(
        channel=_CHANNEL, group=group, after_position=await stream.current_position()
    )
    latest = await stream.publish(command)

    assert await stream.read(
        _reader(_BOB, latest.position, (group,), (grant,)), _request(_CHANNEL)
    ) == RoutedEventPage(events=(latest,))
    assert (
        await stream.read(_reader(_BOB, latest.position, (group,)), _request(_CHANNEL))
        == RoutedEventReadDenied()
    )
    assert (
        await stream.read(
            _reader(_BOB, latest.position, channel_grants=(grant,)), _request(_CHANNEL)
        )
        == RoutedEventReadDenied()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("authentication", "issuer", "subject"),
    [
        (AuthenticationProvenance.LOCAL_TEST, DeclaredIssuer(value="issuer"), "bob"),
        (
            AuthenticationProvenance.UPSTREAM_VERIFIED,
            UnavailableIssuer(kind="unavailable"),
            "bob",
        ),
        (
            AuthenticationProvenance.UPSTREAM_VERIFIED,
            DeclaredIssuer(value="issuer"),
            " ",
        ),
        (AuthenticationProvenance.UPSTREAM_VERIFIED, DeclaredIssuer(value=" "), "bob"),
        (
            AuthenticationProvenance.UPSTREAM_VERIFIED,
            DeclaredIssuer(value="issuer"),
            "\ud83d\ude00",
        ),
    ],
)
async def test_current_channel_grant_does_not_override_invalid_caller_identity(
    database: Database,
    authentication: AuthenticationProvenance,
    issuer: DeclaredIssuer | UnavailableIssuer,
    subject: str,
) -> None:
    stream: RoutedEventStream = DatabaseRoutedEventStream(database)
    group = await _group(database, "ops")
    grant = ChannelGroupGrant(channel=_CHANNEL, group=group, after_position=0)
    event = await stream.publish(
        PublishRoutedEvent(event=_event(), destinations=frozenset({_CHANNEL}))
    )
    verified = _reader(_BOB, event.position, (group,), (grant,))
    denied = verified.model_copy(
        update={
            "caller": CallerContext(
                authentication=authentication,
                subject=SubjectIdentity(issuer=issuer, subject=subject),
            )
        }
    )

    assert await stream.read(denied, _request(_CHANNEL)) == RoutedEventReadDenied()
    assert await stream.read(verified, _request(_CHANNEL)) == RoutedEventPage(
        events=(event,)
    )


@pytest.mark.asyncio
async def test_recreated_group_does_not_inherit_the_previous_instances_channel_grant(
    database: Database,
) -> None:
    stream: RoutedEventStream = DatabaseRoutedEventStream(database)
    original = await _group(database, "ops")
    grant = ChannelGroupGrant(channel=_CHANNEL, group=original, after_position=0)
    await stream.publish(
        PublishRoutedEvent(event=_event(), destinations=frozenset({_CHANNEL}))
    )
    await delete_group(database, "ops")
    replacement = await _group(database, "ops")

    reader = _reader(
        _BOB, await stream.current_position(), (original, replacement), (grant,)
    )
    assert await stream.read(reader, _request(_CHANNEL)) == RoutedEventReadDenied()


@pytest.mark.asyncio
async def test_follow_never_exposes_private_inbox_and_only_replays_while_active(
    database: Database,
) -> None:
    stream: RoutedEventStream = DatabaseRoutedEventStream(database)
    command = PublishRoutedEvent(
        event=_event(), destinations=frozenset({_INBOX, _SHARED})
    )
    await stream.publish(command)
    grant = SharedFeedGrant(
        feed=_SHARED, follower=_BOB, after_position=await stream.current_position()
    )
    latest = await stream.publish(command)
    follower = _reader(_BOB, latest.position, shared_grants=(grant,))

    assert await stream.read(follower, _request(_SHARED)) == RoutedEventPage(
        events=(latest,)
    )
    assert await stream.read(follower, _request(_INBOX)) == RoutedEventReadDenied()
    assert (
        await stream.read(_reader(_BOB, latest.position), _request(_SHARED))
        == RoutedEventReadDenied()
    )


@pytest.mark.asyncio
async def test_feed_pagination_applies_destination_and_cursor_before_limit(
    database: Database,
) -> None:
    stream: RoutedEventStream = DatabaseRoutedEventStream(database)
    await stream.publish(
        PublishRoutedEvent(event=_event(), destinations=frozenset({_CHANNEL}))
    )
    command = PublishRoutedEvent(event=_event(), destinations=frozenset({_INBOX}))
    first = await stream.publish(command)
    second = await stream.publish(command)
    reader = _reader(_ALICE, second.position)

    assert await stream.read(reader, _request(_INBOX, limit=1)) == RoutedEventPage(
        events=(first,)
    )
    assert await stream.read(
        reader, _request(_INBOX, after_position=first.position, limit=1)
    ) == RoutedEventPage(events=(second,))


@pytest.mark.asyncio
async def test_read_excludes_events_published_after_the_grant_snapshot(
    database: Database,
) -> None:
    stream: RoutedEventStream = DatabaseRoutedEventStream(database)
    command = PublishRoutedEvent(event=_event(), destinations=frozenset({_SHARED}))
    first = await stream.publish(command)
    grant = SharedFeedGrant(feed=_SHARED, follower=_BOB, after_position=0)
    reader = _reader(_BOB, first.position, shared_grants=(grant,))
    await stream.publish(command)

    assert await stream.read(reader, _request(_SHARED)) == RoutedEventPage(
        events=(first,)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("owner", "other"),
    [
        (EventUser(issuer="a|b", subject="c"), EventUser(issuer="a", subject="b|c")),
        (
            EventUser(issuer="issuer", subject="\U0001f600"),
            EventUser(issuer="issuer", subject=r"\ud83d\ude00"),
        ),
    ],
)
async def test_private_inbox_keys_preserve_exact_identity(
    database: Database,
    owner: EventUser,
    other: EventUser,
) -> None:
    stream: RoutedEventStream = DatabaseRoutedEventStream(database)
    inbox = PrivateInbox(user=owner)
    occurrence = await stream.publish(
        PublishRoutedEvent(event=_event(owner), destinations=frozenset({inbox}))
    )

    assert await stream.read(
        _reader(owner, occurrence.position), _request(inbox)
    ) == RoutedEventPage(events=(occurrence,))
    assert await stream.read(
        _reader(other, occurrence.position), _request(PrivateInbox(user=other))
    ) == RoutedEventPage(events=())


@pytest.mark.parametrize(
    ("issuer", "subject"), [("\ud800", "valid"), ("valid", "\ud83d\ude00")]
)
def test_event_user_rejects_surrogates_before_publication(
    issuer: str, subject: str
) -> None:
    with pytest.raises(ValidationError, match="Unicode surrogates"):
        EventUser(issuer=issuer, subject=subject)


@pytest.mark.parametrize(("issuer", "subject"), [(" ", "valid"), ("valid", "\t")])
def test_event_user_rejects_blank_identity(issuer: str, subject: str) -> None:
    with pytest.raises(ValidationError, match="must not be blank"):
        EventUser(issuer=issuer, subject=subject)


@pytest.mark.parametrize(
    ("after_position", "limit"),
    [(-1, 1), (0, 0), (0, -1), (True, 1), (0, True), (2**63, 1), (0, 101)],
)
def test_routed_read_rejects_invalid_paging(after_position: int, limit: int) -> None:
    with pytest.raises(ValidationError):
        ReadRoutedEvents(destination=_INBOX, after_position=after_position, limit=limit)


def test_routed_read_requires_an_explicit_destination() -> None:
    with pytest.raises(ValidationError, match="destination"):
        ReadRoutedEvents.model_validate({"after_position": 0, "limit": 1})


def test_publish_cannot_place_event_in_another_users_shared_feed() -> None:
    with pytest.raises(ValidationError, match="verified publisher"):
        PublishRoutedEvent(
            event=_event(), destinations=frozenset({SharedUserFeed(publisher=_BOB)})
        )
