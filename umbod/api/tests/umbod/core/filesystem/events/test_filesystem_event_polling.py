import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from umbod.core.filesystem import AccessGrant, NamespaceDriver, NodeKind, NodeMetadata, Permission, Principal, PrincipalType
from umbod.core.filesystem.authorization import PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.events.cursor import Subscription
from umbod.core.filesystem.events.declarations import FILESYSTEM_EVENTS
from umbod.core.filesystem.events.models import Change, ChangeKind
from umbod.core.filesystem.events.service import FilesystemEventProvider, FilesystemEventRequest
from umbod.core.filesystem.models import DirectoryInheritance, NodeUpdate
from umbod.core.filesystem.stores.events import append_change, high_watermark, read_changes
from umbod.core.messaging import journal
from umbod.core.messaging.event_cursor import CursorCodec, InvalidCursor, Position
from umbod.core.messaging.event_reader import EventOccurrence, EventReader, JournalReader
from umbod.core.messaging.event_service import EventService
from umbod.core.persistence import Database, PersistenceRuntime, TransactionMode
from umbod.infrastructure import create_access_control_driver
from tests.support.filesystem.namespaces import personal_directory, shared_directory
from tests.umbod.core.filesystem.test_verified_identity import snapshot

pytestmark = pytest.mark.asyncio
_READER = snapshot("alice", "issuer", ("team",))
_OUTSIDER = snapshot("alice", "issuer", ())
_USER = Principal(type=PrincipalType.USER, issuer="issuer", id="alice")
_METADATA = NodeMetadata(content_type={}, attributes={})
_CONTENT = ChangeKind.CONTENT_CHANGED
_ENTRY = ChangeKind.CHILD_CREATED
_EXIT = ChangeKind.CHILD_REMOVED
_KEY = "shared-test-key"


@pytest.fixture
def database(filesystem_runtime: PersistenceRuntime) -> Database:
    return filesystem_runtime.database


@pytest.fixture
def service(database: Database) -> EventService:
    return EventService(database, _KEY)


@pytest.fixture
def provider() -> FilesystemEventProvider:
    return FilesystemEventProvider(VerifiedIdentityResolver())


@pytest_asyncio.fixture
async def directory(database: Database, namespace: NamespaceDriver) -> UUID:
    root = await shared_directory(database)
    return (await namespace.create_node(root.id, "watched", NodeKind.DIRECTORY, _METADATA)).id


@pytest_asyncio.fixture
async def file_id(namespace: NamespaceDriver, directory: UUID) -> UUID:
    return (await namespace.create_node(directory, "file", NodeKind.FILE, _METADATA)).id


async def _grant(database: Database, node_id: UUID, *permissions: Permission, recursive: bool = False) -> None:
    await create_access_control_driver(database=database).add_grant(
        AccessGrant(node_id=node_id, principal=_USER, permissions=set(permissions), recursive=recursive)
    )


async def _changes(database: Database, file_id: UUID, times: list[datetime]) -> list[UUID]:
    ids = [uuid4() for _ in times]
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for revision, (event_id, time) in enumerate(zip(ids, times, strict=True), start=2):
            await append_change(session, Change(0, event_id, time, _CONTENT, file_id, revision, None, None))
    return ids


@pytest.mark.parametrize("kind", list(ChangeKind))
async def test_public_reader_projects_only_watched_changes(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    directory: UUID, file_id: UUID, kind: ChangeKind,
) -> None:
    reader: EventReader[FilesystemEventRequest, Change] = JournalReader(service, provider)
    event = next(event for event in FILESYSTEM_EVENTS if event.name == kind)
    is_file = kind in {_CONTENT, ChangeKind.METADATA_CHANGED}
    target = file_id if is_file else directory
    arguments = event.arguments.model_validate({"node_id": str(target).upper()})
    start = await reader.read(_READER, event, arguments)
    assert not start.changes and not start.has_more and not start.truncated
    now = datetime.now(UTC)
    identifier = uuid4()
    if is_file:
        change = Change(0, identifier, now, kind, file_id, 2, None, None)
        expected = event.payload(node_id=file_id, revision=2, uri=f"umbod://filesystem/files/{file_id}")
    else:
        root = (await namespace.get_node(directory)).parent_id
        change = Change(0, identifier, now, kind, directory, None, file_id, root)
        expected = event.payload(node_id=directory, child_id=file_id)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await append_change(session, Change(0, uuid4(), now, _CONTENT, uuid4(), 3, None, None))
        if kind != _EXIT:
            await append_change(session, change)
    if kind == _EXIT:
        await namespace.delete_node(file_id, expected_revision=1)
        async with database.read_session() as session:
            [removed] = await read_changes(
                session, kind=kind, node_id=directory, after=0, through=await high_watermark(session), limit=1,
            )
        identifier, now = removed.event_id, removed.occurred_at
    page = await reader.read(_READER, event, arguments, cursor=start.cursor)
    assert page.changes == (EventOccurrence(str(identifier), now, expected),)
    with pytest.raises(PermissionDenied):
        await reader.read(_OUTSIDER, event, arguments, cursor=start.cursor)


async def test_public_reader_preserves_age_and_count_boundaries(
    database: Database, service: EventService, provider: FilesystemEventProvider, file_id: UUID,
) -> None:
    reader = JournalReader(service, provider)
    event = FILESYSTEM_EVENTS[0]
    arguments = event.arguments.model_validate({"node_id": file_id})
    start = await reader.read(_READER, event, arguments)
    now = datetime.now(UTC)
    ids = await _changes(database, file_id, [now - timedelta(days=1), now, now])
    first = await reader.read(_READER, event, arguments, cursor=start.cursor, max_age_ms=60000, max_events=1)
    assert first.truncated and first.has_more
    assert [row.event_id for row in first.changes] == [str(ids[1])]
    last = await reader.read(_READER, event, arguments, cursor=first.cursor)
    assert not last.truncated and not last.has_more
    assert [row.event_id for row in last.changes] == [str(ids[2])]


async def test_pre_extraction_v1_cursor_preserves_binding_and_position() -> None:
    token = "PkXldr0d6M7kh_f46PAinHsXDPhZq1ob76pS0vsiMWIW4SYASw13ev2B4a6fqKjQq_QvpQ=="
    subscription = Subscription(_USER, _CONTENT, UUID(int=1))
    assert CursorCodec(_KEY).decode(subscription, token) == Position(
        12, datetime(2025, 1, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC),
    )
    with pytest.raises(InvalidCursor):
        CursorCodec("other-key").decode(subscription, token)
    other = Principal(type=PrincipalType.USER, issuer="other-issuer", id="alice")
    with pytest.raises(InvalidCursor):
        CursorCodec(_KEY).decode(Subscription(other, _CONTENT, UUID(int=1)), token)


async def test_replica_resumes_from_v1_filesystem_cursor(database: Database, file_id: UUID) -> None:
    class V1Binding:
        def binding(self) -> bytes:
            return json.dumps([1, "issuer", "alice", "filesystem.file.content_changed", str(file_id)]).encode()

    now = datetime.now(UTC)
    await _changes(database, file_id, [now])
    async with database.read_session() as session:
        sequence = await journal.current_position(session, stream="filesystem")
    token = CursorCodec(_KEY).encode(V1Binding(), Position(sequence, now, datetime.min.replace(tzinfo=UTC)))
    pending = await _changes(database, file_id, [now])

    page = await EventService(database, _KEY).poll(
        FilesystemEventProvider(VerifiedIdentityResolver()), _READER, FilesystemEventRequest(_CONTENT, file_id),
        cursor=token,
    )
    assert [row.event_id for row in page.changes] == pending
    assert not page.has_more and not page.truncated


async def test_bootstrap_skips_history_then_replica_can_retry_and_drain_pages(
    database: Database, service: EventService, provider: FilesystemEventProvider, file_id: UUID,
) -> None:
    request = FilesystemEventRequest(_CONTENT, file_id)
    await _changes(database, file_id, [datetime.now(UTC)])
    start = await service.poll(provider, _READER, request, max_age_ms=10000)
    assert not start.changes and not start.truncated and not start.has_more
    ids = await _changes(database, file_id, [datetime.now(UTC)] * 3)
    replica = EventService(database, _KEY)
    replica_provider = FilesystemEventProvider(VerifiedIdentityResolver())
    first = await replica.poll(replica_provider, _READER, request, cursor=start.cursor, max_events=2)
    retry = await service.poll(provider, _READER, request, cursor=start.cursor, max_events=2)
    assert first.changes == retry.changes and first.cursor != retry.cursor
    assert first.has_more and [row.event_id for row in first.changes] == ids[:2]
    last = await service.poll(provider, _READER, request, cursor=first.cursor, max_events=2)
    assert not last.has_more and [row.event_id for row in last.changes] == ids[2:]
    quiet = await replica.poll(replica_provider, _READER, request, cursor=last.cursor)
    assert not quiet.changes and not quiet.has_more and not quiet.truncated


@pytest.mark.parametrize(("requested", "count"), [(None, 50), (1000, 100)])
async def test_limits_count_visible_rows_and_look_ahead_across_batches(
    database: Database, service: EventService, provider: FilesystemEventProvider,
    file_id: UUID, requested: int | None, count: int,
) -> None:
    request = FilesystemEventRequest(_CONTENT, file_id)
    start = await service.poll(provider, _READER, request)
    now = datetime.now(UTC)
    ids = await _changes(database, file_id, [now] * 49)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await journal.append(session, stream="routed", topics=("a2V5",), document="{}")
    ids.extend(await _changes(database, file_id, [now] * 52))
    await _changes(database, uuid4(), [now])
    async with database.read_session() as session:
        head = await journal.current_position(session, stream="filesystem")

    page = await service.poll(provider, _READER, request, cursor=start.cursor, max_events=requested)
    assert page.has_more and [row.event_id for row in page.changes] == ids[:count]
    subscription = Subscription(_USER, _CONTENT, file_id)
    codec = CursorCodec(_KEY)
    assert codec.decode(subscription, page.cursor).sequence == page.changes[-1].sequence
    last = await service.poll(provider, _READER, request, cursor=page.cursor, max_events=100)
    assert not last.has_more and [row.event_id for row in last.changes] == ids[count:]
    assert codec.decode(subscription, last.cursor).sequence == head > last.changes[-1].sequence


async def test_age_floor_survives_partial_page_without_reporting_gap_again(
    database: Database, service: EventService, provider: FilesystemEventProvider, file_id: UUID,
) -> None:
    request = FilesystemEventRequest(_CONTENT, file_id)
    now = datetime.now(UTC)
    old = now - timedelta(days=2)
    cursor = CursorCodec(_KEY).encode(Subscription(_USER, _CONTENT, file_id), Position(0, old, old))
    ids = await _changes(database, file_id, [old, now, old, now])
    first = await service.poll(provider, _READER, request, cursor=cursor, max_age_ms=60000, max_events=1)
    assert first.truncated and first.has_more and [row.event_id for row in first.changes] == [ids[1]]
    last = await service.poll(provider, _READER, request, cursor=first.cursor)
    assert not last.truncated and not last.has_more and [row.event_id for row in last.changes] == [ids[3]]


async def test_recent_anchor_reports_newly_excluded_visible_changes_only_once(
    database: Database, service: EventService, provider: FilesystemEventProvider, file_id: UUID,
) -> None:
    request = FilesystemEventRequest(_CONTENT, file_id)
    start = await service.poll(provider, _READER, request)
    now = datetime.now(UTC)
    old = now - timedelta(days=1)
    ids = await _changes(database, file_id, [now, old, now])
    first = await service.poll(provider, _READER, request, cursor=start.cursor, max_age_ms=60000, max_events=1)
    assert first.truncated and first.has_more
    assert [row.event_id for row in first.changes] == ids[:1]

    saved = CursorCodec(_KEY).decode(Subscription(_USER, _CONTENT, file_id), first.cursor)
    assert old < saved.floor < saved.anchor
    [at_floor] = await _changes(database, file_id, [saved.floor])
    last = await service.poll(provider, _READER, request, cursor=first.cursor)
    assert not last.truncated and not last.has_more
    assert [row.event_id for row in last.changes] == [ids[2], at_floor]


@pytest.mark.parametrize("recent_count", [2, 100])
async def test_first_page_reports_age_gap_beyond_lookahead_without_skipping_eligible_rows(
    database: Database, service: EventService, provider: FilesystemEventProvider, file_id: UUID, recent_count: int,
) -> None:
    request = FilesystemEventRequest(_CONTENT, file_id)
    now = datetime.now(UTC)
    old = now - timedelta(days=1)
    subscription = Subscription(_USER, _CONTENT, file_id)
    codec = CursorCodec(_KEY)
    cursor = codec.encode(subscription, Position(0, now, old))
    ids = await _changes(database, file_id, [now] * recent_count + [old])

    first = await service.poll(provider, _READER, request, cursor=cursor, max_age_ms=60000, max_events=1)
    assert first.truncated and first.has_more
    assert [row.event_id for row in first.changes] == ids[:1]
    saved = codec.decode(subscription, first.cursor)
    assert saved.sequence == first.changes[0].sequence
    assert old < saved.floor < saved.anchor == now
    expected = ids[1:recent_count]
    if recent_count == 100:
        expected.extend(await _changes(database, file_id, [saved.floor]))
    last = await service.poll(provider, _READER, request, cursor=first.cursor, max_events=100)
    assert not last.truncated and not last.has_more
    assert [row.event_id for row in last.changes] == expected


@pytest.mark.parametrize("readable_tail", [False, True])
async def test_age_gap_after_lookahead_requires_a_readable_child(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    directory: UUID, file_id: UUID,
    readable_tail: bool,
) -> None:
    request = FilesystemEventRequest(_ENTRY, directory)
    await _grant(database, directory, Permission.READ, Permission.DISCOVER)
    start = await service.poll(provider, _OUTSIDER, request)
    children = [await namespace.create_node(directory, str(i), NodeKind.FILE, _METADATA) for i in range(2)]
    for child in children:
        await _grant(database, child.id, Permission.READ, Permission.DISCOVER)
    old = datetime.now(UTC) - timedelta(days=1)
    tail = [file_id, children[0].id] if readable_tail else [file_id]
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for child_id in tail:
            await append_change(session, Change(0, uuid4(), old, _ENTRY, directory, None, child_id, None))

    page = await service.poll(provider, _OUTSIDER, request, cursor=start.cursor, max_age_ms=60000, max_events=1)
    assert [row.child_id for row in page.changes] == [children[0].id]
    assert page.has_more and page.truncated is readable_tail


@pytest.mark.parametrize(
    ("advance", "stale_anchor", "at_saved_floor", "truncated"),
    [(False, False, True, False), (True, True, False, True), (True, False, True, True), (True, False, False, False)],
)
async def test_gap_depends_on_anchor_and_newly_excluded_tail_not_already_expired_rows(
    database: Database, service: EventService, provider: FilesystemEventProvider,
    file_id: UUID, advance: bool, stale_anchor: bool, at_saved_floor: bool, truncated: bool,
) -> None:
    now = datetime.now(UTC)
    old = now - timedelta(days=1)
    position = Position(0, old if stale_anchor else now, old)
    cursor = CursorCodec(_KEY).encode(Subscription(_USER, _CONTENT, file_id), position)
    expired = old - timedelta(seconds=1)
    ids = await _changes(database, file_id, [now] * 99 + [expired, old if at_saved_floor else expired])
    page = await service.poll(
        provider, _READER, FilesystemEventRequest(_CONTENT, file_id), cursor=cursor,
        max_events=1, max_age_ms=60000 if advance else None,
    )
    assert page.has_more and page.truncated is truncated
    assert [row.event_id for row in page.changes] == ids[:1]


async def test_gap_probe_leaves_changes_above_the_watermark_for_the_next_poll(
    database: Database, service: EventService, provider: FilesystemEventProvider, file_id: UUID,
) -> None:
    request = FilesystemEventRequest(_CONTENT, file_id)
    start = await service.poll(provider, _READER, request)
    now = datetime.now(UTC)
    ids = await _changes(database, file_id, [now] * 101)
    first = await service.poll(provider, _READER, request, cursor=start.cursor, max_age_ms=60000, max_events=1)
    assert first.has_more and not first.truncated
    assert [row.event_id for row in first.changes] == ids[:1]
    _, later = await _changes(database, file_id, [now - timedelta(days=1), now])
    resumed = await service.poll(provider, _READER, request, cursor=first.cursor, max_events=100)
    assert resumed.has_more and not resumed.truncated
    assert [row.event_id for row in resumed.changes] == ids[1:]
    last = await service.poll(provider, _READER, request, cursor=resumed.cursor)
    assert [row.event_id for row in last.changes] == [later]


async def test_newly_excluded_hidden_child_does_not_report_age_gap(
    database: Database, service: EventService, provider: FilesystemEventProvider, directory: UUID, file_id: UUID,
) -> None:
    request = FilesystemEventRequest(_ENTRY, directory)
    await _grant(database, directory, Permission.READ, Permission.DISCOVER)
    start = await service.poll(provider, _OUTSIDER, request)
    old = datetime.now(UTC) - timedelta(days=1)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await append_change(session, Change(0, uuid4(), old, _ENTRY, directory, None, file_id, None))

    hidden = await service.poll(provider, _OUTSIDER, request, cursor=start.cursor, max_age_ms=60000)
    assert not hidden.changes and not hidden.truncated and not hidden.has_more
    seen = await service.poll(provider, _READER, request, cursor=start.cursor, max_age_ms=60000)
    assert not seen.changes and seen.truncated and not seen.has_more


async def test_unavailable_position_resets_to_current_head(
    database: Database, service: EventService, provider: FilesystemEventProvider, file_id: UUID,
) -> None:
    request = FilesystemEventRequest(_CONTENT, file_id)
    now = datetime.now(UTC)
    await _changes(database, file_id, [now])
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        ahead = await journal.append(session, stream="routed", topics=("a2V5",), document="{}")
        await journal.append(session, stream="routed", topics=("a2V5",), document="{}")
    cursor = CursorCodec(_KEY).encode(Subscription(_USER, _CONTENT, file_id), Position(ahead, now, now))
    reset = await service.poll(provider, _READER, request, cursor=cursor)
    assert reset.truncated and not reset.changes and not reset.has_more
    ids = await _changes(database, file_id, [datetime.now(UTC)])
    resumed = await service.poll(provider, _READER, request, cursor=reset.cursor)
    assert not resumed.truncated and [row.event_id for row in resumed.changes] == ids


async def test_cursor_rejects_malformed_tampered_or_differently_bound_tokens(
    service: EventService, provider: FilesystemEventProvider,
    namespace: NamespaceDriver, directory: UUID, file_id: UUID,
) -> None:
    request = FilesystemEventRequest(_CONTENT, file_id)
    second = await namespace.create_node(directory, "second", NodeKind.FILE, _METADATA)
    start = await service.poll(provider, _READER, request)
    token = start.cursor
    for invalid in ("", "broken", token + "!", token[:-4] + "!!!!", ("A" if token[0] != "A" else "B") + token[1:]):
        with pytest.raises(InvalidCursor):
            await service.poll(provider, _READER, request, cursor=invalid)
    for caller, kind, target in (
        (snapshot("bob", "issuer", ("team",)), _CONTENT, file_id),
        (_READER, ChangeKind.METADATA_CHANGED, file_id),
        (_READER, _CONTENT, second.id),
    ):
        with pytest.raises(InvalidCursor):
            await service.poll(provider, caller, FilesystemEventRequest(kind, target), cursor=token)


@pytest.mark.parametrize("permission", [Permission.DISCOVER, Permission.READ])
async def test_single_permission_does_not_authorize_bootstrap(
    database: Database, service: EventService, provider: FilesystemEventProvider, file_id: UUID, permission: Permission,
) -> None:
    await _grant(database, file_id, permission)
    with pytest.raises(PermissionDenied):
        await service.poll(provider, _OUTSIDER, FilesystemEventRequest(_CONTENT, file_id))


async def test_empty_resume_rechecks_membership_and_inherited_grants_without_binding_groups(
    database: Database, service: EventService, provider: FilesystemEventProvider, directory: UUID, file_id: UUID,
) -> None:
    request = FilesystemEventRequest(_CONTENT, file_id)
    start = await service.poll(provider, _READER, request)
    with pytest.raises(PermissionDenied):
        await service.poll(provider, _OUTSIDER, request, cursor=start.cursor)
    await _grant(database, directory, Permission.READ, Permission.DISCOVER, recursive=True)
    resumed = await service.poll(provider, _OUTSIDER, request, cursor=start.cursor)
    await create_access_control_driver(database=database).remove_grant(directory, _USER)
    with pytest.raises(PermissionDenied):
        await service.poll(provider, _OUTSIDER, request, cursor=resumed.cursor)


async def test_wrong_kind_unresolved_and_deleted_targets_are_forbidden_even_with_backlog(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    file_id: UUID,
) -> None:
    content = FilesystemEventRequest(_CONTENT, file_id)
    with pytest.raises(PermissionDenied):
        await service.poll(provider, _READER, FilesystemEventRequest(_ENTRY, file_id))
    with pytest.raises(PermissionDenied):
        await service.poll(provider, snapshot("", "issuer", ("team",)), content)
    start = await service.poll(provider, _READER, content)
    await _changes(database, file_id, [datetime.now(UTC)])
    await namespace.delete_node(file_id, expected_revision=1)
    with pytest.raises(PermissionDenied):
        await service.poll(provider, _READER, content, cursor=start.cursor)


async def test_direct_parent_reader_only_sees_current_readable_children_and_no_exits(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    directory: UUID,
) -> None:
    created = FilesystemEventRequest(_ENTRY, directory)
    removed_request = FilesystemEventRequest(_EXIT, directory)
    await _grant(database, directory, Permission.READ, Permission.DISCOVER)
    start = await service.poll(provider, _OUTSIDER, created)
    exits = await service.poll(provider, _OUTSIDER, removed_request)
    hidden = await namespace.create_node(directory, "hidden", NodeKind.FILE, _METADATA)
    quiet = await service.poll(provider, _OUTSIDER, created, cursor=start.cursor, max_events=1)
    assert not quiet.changes and not quiet.has_more and not quiet.truncated
    await _grant(database, hidden.id, Permission.READ, Permission.DISCOVER)
    visible = await namespace.create_node(directory, "visible", NodeKind.FILE, _METADATA)
    await _grant(database, visible.id, Permission.READ, Permission.DISCOVER)
    await namespace.create_node(directory, "private", NodeKind.FILE, _METADATA)
    page = await service.poll(provider, _OUTSIDER, created, cursor=quiet.cursor, max_events=1)
    assert [row.child_id for row in page.changes] == [visible.id] and not page.has_more and not page.truncated
    await namespace.delete_node(visible.id, expected_revision=1)
    removed = await service.poll(provider, _OUTSIDER, removed_request, cursor=exits.cursor)
    assert not removed.changes and not removed.has_more and not removed.truncated


async def test_hidden_entries_between_visible_children_do_not_shorten_pages_or_mask_more_results(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    directory: UUID,
) -> None:
    request = FilesystemEventRequest(_ENTRY, directory)
    await _grant(database, directory, Permission.READ, Permission.DISCOVER)
    start = await service.poll(provider, _OUTSIDER, request)
    visible: list[UUID] = []
    for index in range(6):
        child = await namespace.create_node(directory, str(index), NodeKind.FILE, _METADATA)
        if index % 2 == 0:
            visible.append(child.id)
            await _grant(database, child.id, Permission.READ, Permission.DISCOVER)
    first = await service.poll(provider, _OUTSIDER, request, cursor=start.cursor, max_events=2)
    assert first.has_more and not first.truncated and [row.child_id for row in first.changes] == visible[:2]
    last = await service.poll(provider, _OUTSIDER, request, cursor=first.cursor, max_events=2)
    assert not last.has_more and not last.truncated and [row.child_id for row in last.changes] == visible[2:]


async def test_namespace_reader_sees_proven_deletions_and_readable_moves_but_not_stale_entries(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    directory: UUID,
) -> None:
    created = FilesystemEventRequest(_ENTRY, directory)
    removed_request = FilesystemEventRequest(_EXIT, directory)
    entries = await service.poll(provider, _READER, created)
    exits = await service.poll(provider, _READER, removed_request)
    deleted = await namespace.create_node(directory, "deleted", NodeKind.FILE, _METADATA)
    await namespace.delete_node(deleted.id, expected_revision=1)
    root_id = (await namespace.get_node(directory)).parent_id
    readable = await namespace.create_node(directory, "readable", NodeKind.FILE, _METADATA)
    await namespace.update_details(
        readable.id, details=NodeUpdate(name=readable.name, parent_id=root_id, metadata=_METADATA), expected_revision=1,
    )
    current = await service.poll(provider, _READER, created, cursor=entries.cursor)
    assert not current.changes
    removed = await service.poll(provider, _READER, removed_request, cursor=exits.cursor)
    assert [row.child_id for row in removed.changes] == [deleted.id, readable.id]


async def test_created_replay_rechecks_an_independent_child_without_hiding_allowed_siblings(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    directory: UUID,
) -> None:
    request = FilesystemEventRequest(_ENTRY, directory)
    start = await service.poll(provider, _READER, request)
    hidden = await namespace.create_node(directory, "private", NodeKind.DIRECTORY, _METADATA)
    sibling = await namespace.create_node(directory, "public", NodeKind.FILE, _METADATA)
    policies = create_access_control_driver(database=database)
    await policies.set_inheritance(hidden.id, DirectoryInheritance.INDEPENDENT)
    await _grant(database, hidden.id, Permission.READ, Permission.DISCOVER)
    initial = await service.poll(provider, _READER, request, cursor=start.cursor)
    assert [change.child_id for change in initial.changes] == [hidden.id, sibling.id]
    await policies.remove_grant(hidden.id, _USER)
    retry = await service.poll(provider, _READER, request, cursor=start.cursor)
    assert [change.child_id for change in retry.changes] == [sibling.id]


async def test_removal_requires_both_former_child_access_and_current_recursive_access(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    directory: UUID,
) -> None:
    policies = create_access_control_driver(database=database)
    await policies.set_inheritance(directory, DirectoryInheritance.INDEPENDENT)
    await _grant(database, directory, Permission.READ, Permission.DISCOVER)
    request = FilesystemEventRequest(_EXIT, directory)
    start = await service.poll(provider, _READER, request)
    hidden = await namespace.create_node(directory, "secret", NodeKind.FILE, _METADATA)
    await namespace.delete_node(hidden.id, expected_revision=1)
    await _grant(database, directory, Permission.READ, Permission.DISCOVER, recursive=True)
    visible = await namespace.create_node(directory, "allowed", NodeKind.FILE, _METADATA)
    await namespace.delete_node(visible.id, expected_revision=1)
    page = await service.poll(provider, _READER, request, cursor=start.cursor)
    assert [change.child_id for change in page.changes] == [visible.id]
    await _grant(database, directory, Permission.READ, Permission.DISCOVER)
    retry = await service.poll(provider, _READER, request, cursor=start.cursor)
    assert not retry.changes and not retry.has_more
    await policies.set_inheritance(directory, DirectoryInheritance.INHERIT)
    resumed = await service.poll(provider, _READER, request, cursor=retry.cursor)
    assert not resumed.changes


async def test_incomplete_or_corrupt_removal_evidence_suppresses_only_that_change(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    directory: UUID, file_id: UUID,
) -> None:
    await namespace.delete_node(file_id, expected_revision=1)
    request = FilesystemEventRequest(_EXIT, directory)
    start = await service.poll(provider, _READER, request)
    topic = f"{_EXIT.value}:{directory}"
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        [entry] = await journal.read(
            session, stream="filesystem", topic=topic, after=0, through=await high_watermark(session), limit=1,
        )
        document = json.loads(entry.document)
        parent = document["details"]["evidence"]["before"]["nodes"][1]
        del parent["inheritance"]
        await journal.append(session, stream="filesystem", topics=(topic,), document=json.dumps(document))
        parent["inheritance"] = "invalid"
        await journal.append(session, stream="filesystem", topics=(topic,), document=json.dumps(document))
    allowed = await namespace.create_node(directory, "visible", NodeKind.FILE, _METADATA)
    await namespace.delete_node(allowed.id, expected_revision=1)
    page = await service.poll(provider, _READER, request, cursor=start.cursor, max_events=1)
    assert [change.child_id for change in page.changes] == [allowed.id]
    assert not page.has_more


async def test_exits_without_root_proof_or_with_unreadable_survivors_are_suppressed(
    database: Database, namespace: NamespaceDriver, service: EventService, provider: FilesystemEventProvider,
    directory: UUID,
) -> None:
    request = FilesystemEventRequest(_EXIT, directory)
    private = await personal_directory(database, snapshot("bob", "issuer", ()))
    hidden = await namespace.create_node(private.id, "hidden", NodeKind.FILE, _METADATA)
    root_id = (await namespace.get_node(directory)).parent_id
    assert isinstance(root_id, UUID)
    start = await service.poll(provider, _READER, request)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for child_id, former_root in ((uuid4(), None), (uuid4(), root_id), (uuid4(), private.id), (hidden.id, root_id)):
            await append_change(session, Change(0, uuid4(), datetime.now(UTC), _EXIT, directory, None, child_id, former_root))
    page = await service.poll(provider, _READER, request, cursor=start.cursor, max_events=1)
    assert not page.changes and not page.has_more and not page.truncated
