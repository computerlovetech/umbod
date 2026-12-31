from asyncio import gather
from pathlib import Path

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    delete_skill_source,
    preview_skill_snapshot,
    skill_source_snapshot,
)
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import AllFields, Equals, Query, Unordered
from umbod.core.skills import (
    PublishedSkillSnapshot,
    SkillImportConflict,
    SkillSourceState,
)
from umbod.core.skills.configuration import SkillSourceConfigurationFailure
from umbod.core.skills.snapshot_schema import (
    PENDING_SKILL_SNAPSHOT_TABLE,
    PENDING_SKILL_SOURCE_ID,
    PUBLISHED_SKILL_SNAPSHOT_TABLE,
    PUBLISHED_SKILL_SOURCE_ID,
)
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore


@pytest.mark.asyncio
async def test_sqlite_reopen_preserves_pending_and_published_binary_snapshots(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "skills.sqlite3"
    first = await prepared_sqlite_runtime(database_path)
    try:
        source = await configure_skill_source(first.database)
        store = DatabaseSkillSnapshotStore(first.database, registry=DEFAULT_TARGET_REGISTRY)
        initial = await preview_skill_snapshot(store, source, "live")
        published = await store.approve_candidate(str(source.id), initial.candidate_id)
        assert isinstance(published, PublishedSkillSnapshot)
        pending = await preview_skill_snapshot(store, source, "pending")
    finally:
        await first.shutdown()

    second = await prepared_sqlite_runtime(database_path)
    try:
        reopened = DatabaseSkillSnapshotStore(second.database, registry=DEFAULT_TARGET_REGISTRY)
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
async def test_sqlite_delete_remains_durable_when_candidate_approval_races(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "skills.sqlite3"
    first = await prepared_sqlite_runtime(database_path)
    second = await prepared_sqlite_runtime(database_path)
    try:
        source = await configure_skill_source(first.database)
        source_id = str(source.id)
        store = DatabaseSkillSnapshotStore(first.database, registry=DEFAULT_TARGET_REGISTRY)
        initial = await preview_skill_snapshot(store, source, "live")
        assert isinstance(
            await store.approve_candidate(source_id, initial.candidate_id),
            PublishedSkillSnapshot,
        )
        pending = await preview_skill_snapshot(store, source, "pending")
        concurrent_store = DatabaseSkillSnapshotStore(second.database, registry=DEFAULT_TARGET_REGISTRY)

        removed, approval = await gather(
            delete_skill_source(first.database, source.id, source.configuration_version),
            concurrent_store.approve_candidate(source_id, pending.candidate_id),
        )
        assert removed is True
        assert isinstance(approval, PublishedSkillSnapshot) or (
            approval is SkillImportConflict.CANDIDATE_NOT_PENDING
        )
    finally:
        await second.shutdown()
        await first.shutdown()

    reopened = await prepared_sqlite_runtime(database_path)
    try:
        config = DatabaseSkillSourceConfigurationStore(reopened.database, registry=DEFAULT_TARGET_REGISTRY)
        assert await config.get(source.id) is SkillSourceConfigurationFailure.NOT_FOUND
        async with reopened.database.read_session() as session:
            assert (
                await session.find_one(
                    PENDING_SKILL_SNAPSHOT_TABLE,
                    Query(
                        Equals(PENDING_SKILL_SOURCE_ID, source_id),
                        AllFields(),
                        Unordered(),
                    ),
                )
                is None
            )
            assert (
                await session.find_one(
                    PUBLISHED_SKILL_SNAPSHOT_TABLE,
                    Query(
                        Equals(PUBLISHED_SKILL_SOURCE_ID, source_id),
                        AllFields(),
                        Unordered(),
                    ),
                )
                is None
            )
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_concurrent_sqlite_approvals_publish_once(tmp_path: Path) -> None:
    database_path = tmp_path / "skills.sqlite3"
    first = await prepared_sqlite_runtime(database_path)
    second = await prepared_sqlite_runtime(database_path)
    try:
        source = await configure_skill_source(first.database)
        first_store = DatabaseSkillSnapshotStore(first.database, registry=DEFAULT_TARGET_REGISTRY)
        second_store = DatabaseSkillSnapshotStore(second.database, registry=DEFAULT_TARGET_REGISTRY)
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
