import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.support.groups import delete_group
from umbod.core.group_grants import AgentGrantTarget
from umbod.core.group_grants.schema import GRANT_TABLE
from umbod.core.groups import GroupDeleted
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    CallerSnapshot,
    DeclaredIssuer,
    GroupMembership,
    SubjectIdentity,
)
from umbod.core.groups import GroupInUse, GroupInstance

from umbod.core.identity_directory.models import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.identity_directory.user_models import SubjectUsersLookup
from umbod.core.messaging import (
    DatabaseRoutedEventStream,
    EventUser,
    ReadRoutedEvents,
    RoutedEventReader,
    RoutedEventReadDenied,
    SharedUserFeed,
    SubscriptionGrant,
    SubscriptionGrantResult,
    SubscriptionGrantService,
)
from umbod.core.messaging.stores.subscription_grants import SUBSCRIPTION_GRANT_TABLE
from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    NoFilter,
    Query,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

pytestmark = pytest.mark.asyncio

_ISSUER = "https://issuer"
_FEED = SharedUserFeed(publisher=EventUser(issuer=_ISSUER, subject="publisher"))
_OTHER = SharedUserFeed(publisher=EventUser(issuer=_ISSUER, subject="other"))


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.fixture
def service(database: Database) -> SubscriptionGrantService:
    return SubscriptionGrantService(database, _ISSUER)


def _snapshot(
    subject: str,
    *groups: str,
    issuer: str = _ISSUER,
    authentication: AuthenticationProvenance = AuthenticationProvenance.UPSTREAM_VERIFIED,
) -> CallerSnapshot:
    return CallerSnapshot(
        caller=CallerContext(
            authentication=authentication,
            subject=SubjectIdentity(
                issuer=DeclaredIssuer(value=issuer), subject=subject
            ),
        ),
        groups=GroupMembership(group_ids=groups),
    )


_OWNER = _snapshot("publisher")
_VIEWER = _snapshot("viewer")


async def _observe(database: Database, subject: str, issuer: str = _ISSUER) -> str:
    directory = DatabaseIdentityDirectory(database)
    await directory.observe(
        IdentityObservation(
            issuer=issuer,
            subject=subject,
            claim="groups",
            groups=("team",),
            name=subject,
            email="",
            email_verification="unknown",
            observed_at=datetime.now(UTC),
        )
    )
    (user,) = await directory.find_subject_users(
        SubjectUsersLookup(issuer=issuer, subjects=frozenset({subject}))
    )
    return user.user_id


@pytest_asyncio.fixture
async def direct(database: Database) -> SubscriptionGrant:
    return SubscriptionGrant(feed=_FEED, recipient=await _observe(database, "viewer"))


async def test_direct_grant_is_exact_and_independent_of_routed_reads(
    database: Database,
    service: SubscriptionGrantService,
    direct: SubscriptionGrant,
) -> None:
    assert not await service.can_subscribe(_OWNER, _FEED)
    assert await service.grant(_OWNER, direct) is SubscriptionGrantResult.APPLIED
    assert await service.grant(_OWNER, direct) is SubscriptionGrantResult.APPLIED
    assert await service.can_subscribe(_VIEWER, _FEED)
    assert not await service.can_subscribe(
        _snapshot("viewer", issuer="elsewhere"), _FEED
    )
    assert not await service.can_subscribe(_VIEWER, _OTHER)
    stream = DatabaseRoutedEventStream(database)
    assert await stream.current_position() == 0
    reader = RoutedEventReader(
        caller=_VIEWER.caller,
        authorized_group_instances=frozenset(),
        grant_snapshot_position=0,
        active_channel_grants=frozenset(),
        active_shared_feed_grants=frozenset(),
    )
    assert (
        await stream.read(
            reader, ReadRoutedEvents(destination=_FEED, after_position=0, limit=1)
        )
        == RoutedEventReadDenied()
    )


async def test_group_access_tracks_only_the_current_snapshot(
    database: Database,
    service: SubscriptionGrantService,
    direct: SubscriptionGrant,
) -> None:
    first = SubscriptionGrant(
        feed=_FEED, recipient=await register_group_instance(database, "first")
    )
    team = SubscriptionGrant(
        feed=_FEED, recipient=await register_group_instance(database, "team")
    )
    for assignment in (direct, first, team, team):
        assert (
            await service.grant(_OWNER, assignment) is SubscriptionGrantResult.APPLIED
        )
    for assignment in (direct, first):
        assert (
            await service.revoke(_OWNER, assignment) is SubscriptionGrantResult.APPLIED
        )
    assert await service.can_subscribe(_snapshot("viewer", "first", "team"), _FEED)
    assert not await service.can_subscribe(_snapshot("viewer", "first"), _FEED)
    assert not await service.can_subscribe(_VIEWER, _FEED)
    assert await service.can_subscribe(_snapshot("viewer", "team"), _FEED)
    assert not await service.can_subscribe(_snapshot("viewer", "team"), _OTHER)
    assert await delete_group(database, "team") == GroupInUse()


async def test_agent_subscription_cannot_be_requested_or_used_as_a_group_grant(
    database: Database, service: SubscriptionGrantService
) -> None:
    group = await register_group_instance(database, "team")
    agent = AgentGrantTarget(kind="agent", agent_id=group.instance_id)
    with pytest.raises(ValidationError):
        SubscriptionGrant.model_validate(
            {"feed": _FEED, "recipient": agent.model_dump()}
        )

    assignment = SubscriptionGrant(feed=_FEED, recipient=group)
    viewer = _snapshot("viewer", group.group_id)
    assert await service.grant(_OWNER, assignment) is SubscriptionGrantResult.APPLIED
    assert await service.can_subscribe(viewer, _FEED)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        (row,) = await session.find_many(
            GRANT_TABLE, Query(NoFilter(), AllFields(), Unordered())
        )
        seeded = row.model_copy(update={"target_kind": agent.kind})
        await session.upsert(GRANT_TABLE, UpsertCommand(key=seeded, row=seeded))
    assert await service.revoke(_OWNER, assignment) is SubscriptionGrantResult.APPLIED
    assert not await service.can_subscribe(viewer, _FEED)
    assert not await service.can_subscribe(_snapshot(agent.target_id), _FEED)


async def test_repeated_revoke_preserves_other_feeds_and_recipients(
    database: Database,
    service: SubscriptionGrantService,
    direct: SubscriptionGrant,
) -> None:
    other_user = SubscriptionGrant(
        feed=_FEED, recipient=await _observe(database, "second")
    )
    other_feed = SubscriptionGrant(feed=_OTHER, recipient=direct.recipient)
    await service.grant(_OWNER, direct)
    await service.grant(_OWNER, other_user)
    await service.grant(_snapshot("other"), other_feed)
    for _ in range(2):
        assert await service.revoke(_OWNER, direct) is SubscriptionGrantResult.APPLIED
    assert not await service.can_subscribe(_VIEWER, _FEED)
    assert await service.can_subscribe(_VIEWER, _OTHER)
    assert await service.can_subscribe(_snapshot("second"), _FEED)


@pytest.mark.parametrize(
    "caller",
    [
        _VIEWER,
        _snapshot(
            "publisher",
            authentication=AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED,
        ),
    ],
)
async def test_denial_precedes_lookup_and_preserves_grants(
    caller: CallerSnapshot,
    service: SubscriptionGrantService,
    direct: SubscriptionGrant,
) -> None:
    await service.grant(_OWNER, direct)
    unknown = SubscriptionGrant(feed=_FEED, recipient="missing")
    assert await service.grant(caller, unknown) is SubscriptionGrantResult.DENIED
    assert await service.revoke(caller, direct) is SubscriptionGrantResult.DENIED
    assert await service.can_subscribe(_VIEWER, _FEED)
    assert not await service.can_subscribe(
        _snapshot("viewer", authentication=AuthenticationProvenance.LOCAL_TEST), _FEED
    )


async def test_rejects_unobserved_and_wrong_issuer_ids_and_unregistered_groups(
    database: Database,
    service: SubscriptionGrantService,
) -> None:
    wrong = await _observe(database, "viewer", "wrong")
    missing = GroupInstance(group_id="team", instance_id="a" * 32)
    for recipient in ("missing", wrong, missing):
        assignment = SubscriptionGrant(feed=_FEED, recipient=recipient)
        assert (
            await service.grant(_OWNER, assignment)
            is SubscriptionGrantResult.RECIPIENT_NOT_FOUND
        )
    assert not await service.can_subscribe(_snapshot("viewer", "team"), _FEED)
    assert not await service.can_subscribe(_snapshot("viewer", issuer="wrong"), _FEED)


async def test_direct_grant_limit_counts_utf8_bytes(
    service: SubscriptionGrantService, direct: SubscriptionGrant
) -> None:
    remaining = 2048 - len((_ISSUER * 2 + "viewer").encode())
    subject = "界" * (remaining // 3) + "x" * (remaining % 3)
    for publisher, result in (
        (subject, SubscriptionGrantResult.APPLIED),
        (subject + "x", SubscriptionGrantResult.RESOURCE_TOO_LONG),
    ):
        feed = SharedUserFeed(publisher=EventUser(issuer=_ISSUER, subject=publisher))
        grant = SubscriptionGrant(feed=feed, recipient=direct.recipient)
        assert await service.grant(_snapshot(publisher), grant) is result
        assert await service.can_subscribe(_VIEWER, feed) == (publisher == subject)
        assert await service.revoke(_snapshot(publisher), grant) is result


async def test_oversized_canonical_group_resource_is_rejected(
    database: Database,
    service: SubscriptionGrantService,
) -> None:
    publisher = "界" * 400
    feed = SharedUserFeed(publisher=EventUser(issuer=_ISSUER, subject=publisher))
    assignment = SubscriptionGrant(
        feed=feed, recipient=await register_group_instance(database, "team")
    )
    for change in (service.grant, service.revoke):
        assert (
            await change(_snapshot(publisher), assignment)
            is SubscriptionGrantResult.RESOURCE_TOO_LONG
        )
    assert not await service.can_subscribe(_snapshot("viewer", "team"), feed)


async def test_group_grant_serializes_with_deletion_and_cannot_target_replacement(
    database: Database,
    service: SubscriptionGrantService,
) -> None:
    group = await register_group_instance(database, "team")
    assignment = SubscriptionGrant(feed=_FEED, recipient=group)
    grant, deletion = await asyncio.gather(
        service.grant(_OWNER, assignment), delete_group(database, "team")
    )
    if grant is SubscriptionGrantResult.APPLIED:
        assert deletion == GroupInUse()
        for _ in range(2):
            assert (
                await service.revoke(_OWNER, assignment)
                is SubscriptionGrantResult.APPLIED
            )
        assert await delete_group(database, "team") == GroupDeleted()
    else:
        assert grant is SubscriptionGrantResult.RECIPIENT_NOT_FOUND
        assert deletion == GroupDeleted()
    replacement = await register_group_instance(database, "team")
    assert replacement != group
    assert (
        await service.grant(_OWNER, assignment)
        is SubscriptionGrantResult.RECIPIENT_NOT_FOUND
    )
    assert not await service.can_subscribe(_snapshot("viewer", "team"), _FEED)


async def test_concurrent_grants_persist_once_across_sessions(
    database: Database,
    direct: SubscriptionGrant,
) -> None:
    first = SubscriptionGrantService(database, _ISSUER)
    second = SubscriptionGrantService(database, _ISSUER)
    results = await asyncio.gather(
        first.grant(_OWNER, direct), second.grant(_OWNER, direct)
    )
    assert results == [SubscriptionGrantResult.APPLIED] * 2
    assert await second.can_subscribe(_VIEWER, _FEED)
    async with database.read_session() as session:
        rows = await session.find_many(
            SUBSCRIPTION_GRANT_TABLE, Query(NoFilter(), AllFields(), Unordered())
        )
        assert len(rows) == 1


async def test_failed_write_rolls_back(
    database: Database,
    service: SubscriptionGrantService,
    direct: SubscriptionGrant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transaction = database.session

    @asynccontextmanager
    async def failing_session(
        *, mode: TransactionMode
    ) -> AsyncGenerator[DatabaseSession]:
        async with transaction(mode=mode) as session:
            yield session
            raise RuntimeError("abort transaction")

    monkeypatch.setattr(database, "session", failing_session)
    with pytest.raises(RuntimeError, match="abort transaction"):
        await service.grant(_OWNER, direct)
    assert not await service.can_subscribe(_VIEWER, _FEED)
