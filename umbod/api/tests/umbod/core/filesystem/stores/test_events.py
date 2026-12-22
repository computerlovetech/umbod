from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from tests.support.filesystem.namespaces import personal_directory, shared_directory
from tests.umbod.core.filesystem.test_authorized_content import (
    caller,
    content_context as content_context,
    metadata,
    stream,
)
from tests.umbod.core.filesystem.test_upload_sessions import UploadContext, uploads as uploads
from umbod.core.filesystem.errors import RevisionConflict
from umbod.core.filesystem.events.models import Change, ChangeKind
from umbod.core.filesystem.models import NodeKind, NodeMetadata, NodeUpdate
from umbod.core.filesystem.stores.events import append_change, high_watermark, read_changes
from umbod.core.filesystem.stores.namespace import DatabaseNamespace
from umbod.core.messaging import journal
from umbod.core.persistence import Database, PersistenceRuntime, TransactionMode

pytestmark = pytest.mark.asyncio


async def changes(database: Database, kind: ChangeKind, node_id: UUID) -> list[Change]:
    async with database.read_session() as session:
        return await read_changes(
            session, kind=kind, node_id=node_id, after=0,
            through=await high_watermark(session), limit=20,
        )


async def test_change_round_trip_uses_occurrence_position_and_preserves_removal_evidence(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    change = Change(999, uuid4(), datetime.now(UTC), ChangeKind.CHILD_REMOVED, uuid4(), None, uuid4(), uuid4())
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await append_change(session, change)
        position = await journal.current_position(session, stream="filesystem")
    assert await changes(database, change.kind, change.node_id) == [replace(change, sequence=position)]


@pytest.mark.parametrize("wrong_kind", [True, False], ids=["kind", "node"])
async def test_replay_rejects_documents_delivered_to_another_topic(
    filesystem_runtime: PersistenceRuntime, wrong_kind: bool,
) -> None:
    database = filesystem_runtime.database
    change = Change(0, uuid4(), datetime.now(UTC), ChangeKind.CONTENT_CHANGED, uuid4(), 1, None, None)
    kind = ChangeKind.METADATA_CHANGED if wrong_kind else change.kind
    node_id = change.node_id if wrong_kind else uuid4()
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await append_change(session, change)
        [entry] = await journal.read(
            session, stream="filesystem", topic=f"{change.kind.value}:{change.node_id}",
            after=0, through=await high_watermark(session), limit=1,
        )
        await journal.append(
            session, stream="filesystem", topics=(f"{kind.value}:{node_id}",), document=entry.document,
        )
    with pytest.raises(ValueError, match="topic"):
        await changes(database, kind, node_id)


async def test_inconsistent_details_and_non_utc_timestamps_fail_before_append(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    change = Change(0, uuid4(), datetime.now(UTC), ChangeKind.CONTENT_CHANGED, uuid4(), 1, None, None)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        with pytest.raises(ValueError, match="details"):
            await append_change(session, replace(change, kind=ChangeKind.CHILD_CREATED))
        with pytest.raises(ValueError, match="details"):
            await append_change(session, replace(change, child_id=uuid4()))
        with pytest.raises(ValueError, match="UTC"):
            await append_change(session, replace(change, occurred_at=datetime.now(timezone(timedelta(hours=1)))))
        assert await high_watermark(session) == 0


async def test_provisioned_roots_and_containers_do_not_enter_journal(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    await personal_directory(database, caller())
    await shared_directory(database)
    async with database.read_session() as session:
        assert await high_watermark(session) == 0


async def test_move_and_delete_record_direct_exits_with_former_namespace(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    namespace = DatabaseNamespace(database)
    home = await personal_directory(database, caller())
    folder = await namespace.create_node(home.id, "folder", NodeKind.DIRECTORY, metadata())
    file = await namespace.create_node(home.id, "file", NodeKind.FILE, metadata())
    moved = await namespace.update_details(
        file.id, expected_revision=file.revision,
        details=NodeUpdate(
            parent_id=folder.id, name="moved",
            metadata=NodeMetadata(content_type="text/plain", attributes={}),
        ),
    )
    await namespace.delete_node(file.id, expected_revision=moved.revision)

    created = await changes(database, ChangeKind.CHILD_CREATED, home.id)
    assert [entry.child_id for entry in created] == [folder.id, file.id]
    [exit_home] = await changes(database, ChangeKind.CHILD_REMOVED, home.id)
    [enter_folder] = await changes(database, ChangeKind.CHILD_CREATED, folder.id)
    [exit_folder] = await changes(database, ChangeKind.CHILD_REMOVED, folder.id)
    assert exit_home.sequence < enter_folder.sequence < exit_folder.sequence
    for change in (exit_home, enter_folder, exit_folder):
        assert change.namespace_root_id == home.id
        assert change.child_id == file.id
    [details] = await changes(database, ChangeKind.METADATA_CHANGED, file.id)
    assert details.revision == moved.revision


async def test_metadata_and_rename_ignore_revision_only_and_rejected_updates(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    namespace = DatabaseNamespace(database)
    home = await personal_directory(database, caller())
    file = await namespace.create_node(home.id, "file", NodeKind.FILE, metadata())
    unchanged = await namespace.update_metadata(
        file.id, metadata=metadata(), expected_revision=file.revision,
    )
    updated = await namespace.update_metadata(
        file.id, metadata=NodeMetadata(content_type="text/plain", attributes={}),
        expected_revision=unchanged.revision,
    )
    renamed = await namespace.update_details(
        file.id, expected_revision=updated.revision,
        details=NodeUpdate(parent_id=home.id, name="renamed", metadata=updated.metadata),
    )
    with pytest.raises(RevisionConflict):
        await namespace.update_metadata(file.id, metadata=metadata(), expected_revision=file.revision)

    recorded = await changes(database, ChangeKind.METADATA_CHANGED, file.id)
    assert [change.revision for change in recorded] == [updated.revision, renamed.revision]
    assert len(await changes(database, ChangeKind.CHILD_CREATED, home.id)) == 1
    assert await changes(database, ChangeKind.CHILD_REMOVED, home.id) == []


async def test_upload_publication_is_creation_only_then_replacement_is_a_change(
    uploads: UploadContext,
) -> None:
    context = uploads.content
    upload = await uploads.service.begin(caller(), context.root_id, "file", metadata(), 1)
    await uploads.service.put(caller(), upload.id, "application/octet-stream", stream(b"x"))
    assert await changes(context.database, ChangeKind.CHILD_CREATED, context.root_id) == []
    result = await uploads.service.complete(caller(), upload.id)
    await uploads.service.complete(caller(), upload.id)
    file = result.node
    [entry] = await changes(context.database, ChangeKind.CHILD_CREATED, context.root_id)
    assert entry.child_id == file.id
    assert await changes(context.database, ChangeKind.CONTENT_CHANGED, file.id) == []

    await context.service.replace_content(
        caller(), file.id, stream(b"y"), expected_revision=file.revision,
    )
    [change] = await changes(context.database, ChangeKind.CONTENT_CHANGED, file.id)
    assert change.revision == file.revision + 1
