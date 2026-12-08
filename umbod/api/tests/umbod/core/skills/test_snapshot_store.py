from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from uuid import UUID

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.skill_snapshot_persistence import (
    RecordingReader,
    configure_skill_source,
    preview_skill_snapshot,
    skill_source_definition,
    skill_source_snapshot,
)
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    PersistenceOperationError,
    ReadSession,
    TransactionMode,
)
from umbod.core.skills import (
    GitSkillSource,
    PublishedSkillSnapshot,
    SkillImportConflict,
    SkillImportPreview,
    SkillSourceSnapshot,
    SkillSourceState,
    SkillSync,
    UnpublishedSkillSource,
)
from umbod.core.skills.configuration import ConfiguredSkillSource
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_prepare_reads_the_configured_uuid_revision_and_github_app_access(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    config = DatabaseSkillSourceConfigurationStore(database)
    updated = await config.replace(source.id, 1, skill_source_definition("next"))
    assert isinstance(updated, ConfiguredSkillSource)
    store = DatabaseSkillSnapshotStore(database)
    reader = RecordingReader(skill_source_snapshot("first"))

    preview = await SkillSync(reader, store).prepare(str(source.id), 2)

    assert isinstance(preview, SkillImportPreview)
    assert preview.candidate_id == str(UUID(preview.candidate_id))
    assert preview.baseline.source_id == str(source.id)
    assert preview.baseline.configuration_version == 2
    assert preview.baseline.publication_version == 0
    assert preview.skill_count == 1
    assert reader.calls == [updated.source.config]
    state = await store.read_source_state(str(source.id))
    assert isinstance(state, SkillSourceState)
    assert state.source == updated.source.config
    assert isinstance(state.published, UnpublishedSkillSource)


@pytest.mark.asyncio
async def test_approval_is_source_scoped_and_latest_successful_preview_supersedes_older_one(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    other = await configure_skill_source(database)
    store = DatabaseSkillSnapshotStore(database)
    first = await preview_skill_snapshot(store, source, "first")
    latest = await preview_skill_snapshot(store, source, "latest")
    other_preview = await preview_skill_snapshot(store, other, "other")

    assert (
        await store.approve_candidate(str(other.id), latest.candidate_id)
        is SkillImportConflict.CANDIDATE_NOT_PENDING
    )
    assert (
        await store.approve_candidate(str(source.id), first.candidate_id)
        is SkillImportConflict.CANDIDATE_NOT_PENDING
    )
    result = await store.approve_candidate(str(source.id), latest.candidate_id)
    assert isinstance(result, PublishedSkillSnapshot)
    assert result.snapshot == skill_source_snapshot("latest")
    other_result = await store.approve_candidate(
        str(other.id), other_preview.candidate_id
    )
    assert isinstance(other_result, PublishedSkillSnapshot)
    assert other_result.snapshot == skill_source_snapshot("other")


@pytest.mark.asyncio
async def test_configuration_change_invalidates_pending_but_retains_publication(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    source_id = str(source.id)
    store = DatabaseSkillSnapshotStore(database)
    initial = await preview_skill_snapshot(store, source, "live")
    published = await store.approve_candidate(source_id, initial.candidate_id)
    assert isinstance(published, PublishedSkillSnapshot)
    pending = await preview_skill_snapshot(store, source, "pending")

    updated = await DatabaseSkillSourceConfigurationStore(database).replace(
        source.id, source.configuration_version, skill_source_definition("next")
    )

    assert isinstance(updated, ConfiguredSkillSource)
    assert (
        await store.approve_candidate(source_id, pending.candidate_id)
        is SkillImportConflict.CANDIDATE_NOT_PENDING
    )
    state = await store.read_source_state(source_id)
    assert isinstance(state, SkillSourceState)
    assert state.baseline.configuration_version == updated.configuration_version
    assert state.baseline.publication_version == published.publication_version
    assert state.published == published


class PausedReader(RecordingReader):
    def __init__(
        self, snapshot: SkillSourceSnapshot, on_read: Callable[[], Awaitable[None]]
    ) -> None:
        super().__init__(snapshot)
        self._on_read = on_read

    async def read_snapshot(self, source: GitSkillSource) -> SkillSourceSnapshot:
        await self._on_read()
        return await super().read_snapshot(source)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["configuration", "publication"])
async def test_prepare_rejects_stale_baseline_when_state_changes_during_read(
    database: Database, change: str
) -> None:
    source = await configure_skill_source(database)
    source_id = str(source.id)
    store = DatabaseSkillSnapshotStore(database)
    pending = await preview_skill_snapshot(store, source, "pending")

    async def change_state() -> None:
        if change == "configuration":
            result = await DatabaseSkillSourceConfigurationStore(database).replace(
                source.id, source.configuration_version, skill_source_definition("next")
            )
            assert isinstance(result, ConfiguredSkillSource)
        else:
            approved = await store.approve_candidate(source_id, pending.candidate_id)
            assert isinstance(approved, PublishedSkillSnapshot)

    reader = PausedReader(skill_source_snapshot("stale"), change_state)
    result = await SkillSync(reader, store).prepare(
        source_id, source.configuration_version
    )

    assert result is SkillImportConflict.STALE_PREVIEW
    assert reader.calls == [source.source.config]


@pytest.mark.asyncio
async def test_failed_approval_transaction_keeps_the_publication_and_pending_candidate(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await configure_skill_source(database)
    source_id = str(source.id)
    store = DatabaseSkillSnapshotStore(database)
    initial = await preview_skill_snapshot(store, source, "live")
    published = await store.approve_candidate(source_id, initial.candidate_id)
    assert isinstance(published, PublishedSkillSnapshot)
    pending = await preview_skill_snapshot(store, source, "pending")
    session = database.session

    @asynccontextmanager
    async def failing_session(
        *, mode: TransactionMode
    ) -> AsyncIterator[DatabaseSession]:
        async with session(mode=mode) as transaction:
            yield transaction
            raise PersistenceOperationError("Commit failed")

    with monkeypatch.context() as failed_commit:
        failed_commit.setattr(database, "session", failing_session)
        result = await store.approve_candidate(source_id, pending.candidate_id)

    assert result is SkillImportConflict.STORAGE_UNAVAILABLE
    state = await store.read_source_state(source_id)
    assert isinstance(state, SkillSourceState)
    assert state.published == published
    approved = await store.approve_candidate(source_id, pending.candidate_id)
    assert isinstance(approved, PublishedSkillSnapshot)
    assert approved.snapshot == skill_source_snapshot("pending")


@pytest.mark.asyncio
async def test_storage_read_failure_skips_source_reader(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable() -> AbstractAsyncContextManager[ReadSession]:
        raise PersistenceOperationError("Read failed")

    monkeypatch.setattr(database, "read_session", unavailable)
    reader = RecordingReader(skill_source_snapshot("unread"))
    sync = SkillSync(reader, DatabaseSkillSnapshotStore(database))

    assert (
        await sync.prepare("unavailable", 1) is SkillImportConflict.STORAGE_UNAVAILABLE
    )
    assert reader.calls == []
