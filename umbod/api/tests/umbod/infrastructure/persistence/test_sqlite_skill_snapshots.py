from asyncio import gather
from pathlib import Path

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    preview_skill_snapshot,
    skill_source_snapshot,
)
from umbod.core.skills import (
    PublishedSkillSnapshot,
    SkillImportConflict,
    SkillSourceState,
)
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


@pytest.mark.asyncio
async def test_sqlite_reopen_preserves_pending_and_published_binary_snapshots(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "skills.sqlite3"
    first = await prepared_sqlite_runtime(database_path)
    try:
        source = await configure_skill_source(first.database)
        store = DatabaseSkillSnapshotStore(first.database)
        initial = await preview_skill_snapshot(store, source, "live")
        published = await store.approve_candidate(str(source.id), initial.candidate_id)
        assert isinstance(published, PublishedSkillSnapshot)
        pending = await preview_skill_snapshot(store, source, "pending")
    finally:
        await first.shutdown()

    second = await prepared_sqlite_runtime(database_path)
    try:
        reopened = DatabaseSkillSnapshotStore(second.database)
        state = await reopened.read_source_state(str(source.id))
        assert isinstance(state, SkillSourceState)
        assert state.published == published
        assert published.snapshot == skill_source_snapshot("live")
        approved = await reopened.approve_candidate(
            str(source.id), pending.candidate_id
        )
        assert isinstance(approved, PublishedSkillSnapshot)
        assert approved.snapshot == skill_source_snapshot("pending")
        assert approved.publication_version == published.publication_version + 1
    finally:
        await second.shutdown()


@pytest.mark.asyncio
async def test_concurrent_sqlite_approvals_publish_once(tmp_path: Path) -> None:
    database_path = tmp_path / "skills.sqlite3"
    first = await prepared_sqlite_runtime(database_path)
    second = await prepared_sqlite_runtime(database_path)
    try:
        source = await configure_skill_source(first.database)
        first_store = DatabaseSkillSnapshotStore(first.database)
        second_store = DatabaseSkillSnapshotStore(second.database)
        preview = await preview_skill_snapshot(first_store, source, "pending")

        results = await gather(
            first_store.approve_candidate(str(source.id), preview.candidate_id),
            second_store.approve_candidate(str(source.id), preview.candidate_id),
        )

        assert SkillImportConflict.CANDIDATE_NOT_PENDING in results
        publications = [
            result for result in results if isinstance(result, PublishedSkillSnapshot)
        ]
        assert len(publications) == 1
        assert publications[0].publication_version == 1
        state = await second_store.read_source_state(str(source.id))
        assert isinstance(state, SkillSourceState)
        assert state.published == publications[0]
    finally:
        await second.shutdown()
        await first.shutdown()
