from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from uuid import uuid4

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.umbod.infrastructure.persistence.legacy_sqlite import RESTORE_UNVERSIONED_SCHEMA
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.skills import SkillGrantFailure, SkillRef, SkillSourceState
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


@pytest.mark.asyncio
async def test_sqlite_adds_empty_grant_table_without_changing_existing_groups_and_publications(
    tmp_path: Path,
) -> None:
    path = tmp_path / "existing.sqlite3"
    initial = await prepared_sqlite_runtime(path)
    try:
        group = await register_skill_group(initial.database, "existing")
        source = await configure_skill_source(initial.database)
        original = await publish_skills(
            DatabaseSkillSnapshotStore(initial.database), source, "live", "triage"
        )
    finally:
        await initial.shutdown()
    with closing(connect(path, autocommit=True)) as connection:
        connection.execute("DROP TABLE skill_group_grants").close()
        connection.executescript(RESTORE_UNVERSIONED_SCHEMA).close()

    prepared = await prepared_sqlite_runtime(path)
    try:
        assert (
            await DatabaseGroupInstanceLookup(prepared.database).find_group_instance(
                group.group_id
            )
            == group
        )
        state = await DatabaseSkillSnapshotStore(prepared.database).read_source_state(
            str(source.id)
        )
        assert isinstance(state, SkillSourceState)
        assert state.published == original
        grants = DatabaseSkillGrantService(prepared.database)
        assert await grants.list_for_group(group) == ()
        assert (
            await grants.grant(group, SkillRef(source_id=source.id, name="triage"))
            is True
        )
    finally:
        await prepared.shutdown()


@pytest.mark.asyncio
async def test_sqlite_reopen_preserves_idempotent_source_scoped_skill_grants(
    tmp_path: Path,
) -> None:
    path = tmp_path / "grants.sqlite3"
    initial = await prepared_sqlite_runtime(path)
    try:
        group = await register_skill_group(initial.database, "Team")
        other = await register_skill_group(initial.database, "team")
        source = await configure_skill_source(initial.database)
        second_source = await configure_skill_source(initial.database)
        snapshots = DatabaseSkillSnapshotStore(initial.database)
        await publish_skills(snapshots, source, "first", "triage")
        await publish_skills(snapshots, second_source, "second", "triage")
        ref = SkillRef(source_id=source.id, name="triage")
        grants = DatabaseSkillGrantService(initial.database)
        assert await grants.grant(group, ref) is True
        assert await grants.grant(group, ref) is True
    finally:
        await initial.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        grants = DatabaseSkillGrantService(reopened.database)
        assert await grants.list_for_group(group) == (ref,)
        assert await grants.list_for_group(other) == ()
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_sqlite_invalid_grant_row_reports_storage_unavailable(
    tmp_path: Path,
) -> None:
    path = tmp_path / "corrupt.sqlite3"
    runtime = await prepared_sqlite_runtime(path)
    try:
        group = await register_skill_group(runtime.database, "team")
        with closing(connect(path, autocommit=True)) as connection:
            connection.execute(
                "INSERT INTO skill_group_grants (source_id, skill_name, group_instance_id) VALUES (?, ?, ?)",
                (uuid4().hex, "triage", group.instance_id),
            ).close()

        assert (
            await DatabaseSkillGrantService(runtime.database).list_for_group(group)
            is SkillGrantFailure.STORAGE_UNAVAILABLE
        )
    finally:
        await runtime.shutdown()
