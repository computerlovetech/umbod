from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from messaging.models import MessagingEvent
from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.callers.models import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
    UnavailableIssuer,
)
from umbod.core.groups.models import GroupInstance, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import (
    DatabaseGroupInstanceLookup,
    read_group_instance,
)
from umbod.core.groups.stores.registration import register_group_in_session
from umbod.core.messaging import (
    DatabaseEventStream,
    DatabaseRecipientEventStream,
    GroupAudience,
    RecipientEventCaller,
    RecipientEventPage,
    RecipientEventRead,
    RecipientEventReadDenied,
    RecipientEventStream,
    RecipientGroupNotCurrent,
    UserAudience,
    append_recipient_event_in_session,
)
from umbod.core.persistence import Database, TransactionMode


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


def _caller(
    issuer: str,
    subject: str,
    groups: tuple[GroupInstance, ...] = (),
    *,
    authentication: AuthenticationProvenance = AuthenticationProvenance.UPSTREAM_VERIFIED,
) -> RecipientEventCaller:
    return RecipientEventCaller(
        caller=CallerContext(
            authentication=authentication,
            subject=SubjectIdentity(
                issuer=DeclaredIssuer(value=issuer), subject=subject
            ),
        ),
        authorized_group_instances=frozenset(groups),
    )


def _event(subject: str) -> MessagingEvent:
    return MessagingEvent(event_type="connector.configuration.changed", subject=subject)


async def _register_group(database: Database, group_id: str) -> GroupAudience:
    await create_group_management(database).register_group(
        RegisterGroup(group_id=group_id)
    )
    group = await DatabaseGroupInstanceLookup(database).find_group_instance(group_id)
    assert group is not None
    return GroupAudience(group=group)


@pytest.mark.asyncio
async def test_user_recipient_requires_exact_verified_issuer_and_subject(
    database: Database,
) -> None:
    stream: RecipientEventStream = DatabaseRecipientEventStream(database)
    audience = UserAudience(issuer=" Issuer ", subject=" Subject ")
    request = RecipientEventRead(audience=audience, after_sequence=0, limit=1)
    event = await stream.append(audience, _event("private"))

    assert await stream.read(
        _caller(" Issuer ", " Subject "), request
    ) == RecipientEventPage(events=(event,))
    for caller in (
        _caller("Issuer", " Subject "),
        _caller("other issuer", " Subject "),
        _caller(" Issuer ", " subject "),
        _caller(
            " Issuer ", " Subject ", authentication=AuthenticationProvenance.LOCAL_TEST
        ),
    ):
        assert await stream.read(caller, request) == RecipientEventReadDenied()


@pytest.mark.asyncio
async def test_pagination_filters_audience_before_limit(database: Database) -> None:
    stream: RecipientEventStream = DatabaseRecipientEventStream(database)
    audience = UserAudience(issuer="a|b", subject="c")
    other = UserAudience(issuer="a", subject="b|c")
    caller = _caller(audience.issuer, audience.subject)
    await stream.append(other, _event("before"))
    await stream.append(
        audience,
        MessagingEvent(event_type="filesystem.discovery_changed", subject="wrong type"),
    )
    first = await stream.append(audience, _event("first"))
    await stream.append(other, _event("between"))
    second = await stream.append(audience, _event("second"))

    event_types = ("connector.configuration.changed",)
    initial = RecipientEventRead(
        audience=audience, after_sequence=0, limit=1, event_types=event_types
    )
    resumed = RecipientEventRead(
        audience=audience,
        after_sequence=first.sequence,
        limit=1,
        event_types=event_types,
    )
    zero = RecipientEventRead(audience=audience, after_sequence=0, limit=0)

    assert await stream.read(caller, initial) == RecipientEventPage(events=(first,))
    assert await stream.read(caller, resumed) == RecipientEventPage(events=(second,))
    assert await stream.read(caller, zero) == RecipientEventPage(events=())
    assert await stream.read(_caller(other.issuer, other.subject), resumed) == (
        RecipientEventReadDenied()
    )


@pytest.mark.asyncio
async def test_group_replay_checks_membership_on_each_read(database: Database) -> None:
    stream: RecipientEventStream = DatabaseRecipientEventStream(database)
    audience = await _register_group(database, "shared")
    event = await stream.append(audience, _event("group event"))
    request = RecipientEventRead(audience=audience, after_sequence=0, limit=10)

    assert await stream.read(
        _caller("issuer", "first", (audience.group,)), request
    ) == (RecipientEventPage(events=(event,)))
    assert (
        await stream.read(_caller("issuer", "first"), request)
        == RecipientEventReadDenied()
    )
    assert await stream.read(
        _caller("issuer", "second", (audience.group,)), request
    ) == (RecipientEventPage(events=(event,)))


@pytest.mark.asyncio
async def test_group_membership_without_verified_identity_does_not_grant_replay(
    database: Database,
) -> None:
    stream: RecipientEventStream = DatabaseRecipientEventStream(database)
    audience = await _register_group(database, "shared")
    request = RecipientEventRead(audience=audience, after_sequence=0, limit=10)
    unavailable = RecipientEventCaller(
        caller=CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(
                issuer=UnavailableIssuer(kind="unavailable"), subject="member"
            ),
        ),
        authorized_group_instances=frozenset({audience.group}),
    )
    for caller in (
        unavailable,
        _caller(" ", "member", (audience.group,)),
        _caller("issuer", " ", (audience.group,)),
        _caller(
            "issuer",
            "member",
            (audience.group,),
            authentication=AuthenticationProvenance.LOCAL_TEST,
        ),
    ):
        assert await stream.read(caller, request) == RecipientEventReadDenied()


@pytest.mark.asyncio
async def test_recreated_group_cannot_replay_earlier_registration(
    database: Database,
) -> None:
    stream: RecipientEventStream = DatabaseRecipientEventStream(database)
    original = await _register_group(database, "shared")
    caller = _caller("issuer", "member", (original.group,))
    await stream.append(original, _event("original"))
    await create_group_management(database).delete_group("shared")
    replacement = await _register_group(database, "shared")
    new_event = await stream.append(replacement, _event("replacement"))

    assert (
        await stream.read(
            caller, RecipientEventRead(audience=original, after_sequence=0, limit=10)
        )
        == RecipientEventReadDenied()
    )
    replacement_read = RecipientEventRead(
        audience=replacement, after_sequence=0, limit=10
    )
    assert await stream.read(caller, replacement_read) == RecipientEventReadDenied()
    assert await stream.read(
        _caller("issuer", "member", (replacement.group,)), replacement_read
    ) == RecipientEventPage(events=(new_event,))
    with pytest.raises(RecipientGroupNotCurrent):
        await stream.append(original, _event("stale registration"))


@pytest.mark.asyncio
async def test_unknown_group_append_rolls_back_producer_mutation(
    database: Database,
) -> None:
    audience = GroupAudience(
        group=GroupInstance(group_id="unknown", instance_id="a" * 32)
    )

    async def write_to_unknown_group() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_group_in_session(session, "producer-mutation")
            await append_recipient_event_in_session(
                session, audience, _event("rejected")
            )

    with pytest.raises(RecipientGroupNotCurrent):
        await write_to_unknown_group()

    assert (
        await DatabaseGroupInstanceLookup(database).find_group_instance(
            "producer-mutation"
        )
        is None
    )


@pytest.mark.asyncio
async def test_rolled_back_event_is_not_visible(database: Database) -> None:
    audience = UserAudience(issuer="issuer", subject="recipient")
    stream: RecipientEventStream = DatabaseRecipientEventStream(database)

    async def append_and_abort() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await append_recipient_event_in_session(
                session, audience, _event("rolled back")
            )
            raise RuntimeError("abort transaction")

    with pytest.raises(RuntimeError, match="abort transaction"):
        await append_and_abort()

    assert await stream.read(
        _caller(audience.issuer, audience.subject),
        RecipientEventRead(audience=audience, after_sequence=0, limit=10),
    ) == RecipientEventPage(events=())


@pytest.mark.asyncio
async def test_group_append_uses_the_producers_write_transaction(
    database: Database,
) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await register_group_in_session(session, "new-group")
        group = await read_group_instance(session, "new-group")
        assert group is not None
        audience = GroupAudience(group=group)
        written = await append_recipient_event_in_session(
            session, audience, _event("created")
        )

    stream: RecipientEventStream = DatabaseRecipientEventStream(database)
    assert await stream.read(
        _caller("issuer", "member", (audience.group,)),
        RecipientEventRead(audience=audience, after_sequence=0, limit=10),
    ) == RecipientEventPage(events=(written,))


@pytest.mark.asyncio
async def test_recipient_events_do_not_affect_runtime_reading_or_sequencing(
    database: Database,
) -> None:
    runtime = DatabaseEventStream(database)
    private: RecipientEventStream = DatabaseRecipientEventStream(database)
    user = UserAudience(issuer="issuer", subject="recipient")
    group = await _register_group(database, "shared")
    await private.append(user, _event("private user"))
    expected = await runtime.append(_event("runtime"))
    await private.append(group, _event("private group"))

    assert expected.sequence == 1
    assert await runtime.list_after(0, 10) == [expected]
    assert await runtime.list_after_types(
        0, 10, ("connector.configuration.changed",)
    ) == [expected]
