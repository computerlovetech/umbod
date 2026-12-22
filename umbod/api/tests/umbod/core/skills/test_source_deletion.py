import pytest

from tests.support.skill_grant_persistence import preview_skills, publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.persistence import Database, TransactionMode
from umbod.core.skills import SkillRef
from umbod.core.skills.deletion import (
    SourceDeletionFailure,
    SourceDeletionTarget,
    delete_prepared_skill_source_in_session,
    prepare_delete_skill_source_in_session,
)
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


@pytest.mark.asyncio
async def test_source_deletion_rechecks_publication_and_exact_grants_before_cleanup(database: Database) -> None:
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database)
    grants = DatabaseSkillGrantService(database)
    team = await register_skill_group(database, "team")
    first = SkillRef(source_id=source.id, name="first")
    second = SkillRef(source_id=source.id, name="second")
    async with database.read_session() as session:
        original = await prepare_delete_skill_source_in_session(session, source.id, source.configuration_version)
    assert isinstance(original, SourceDeletionTarget)
    await publish_skills(snapshots, source, "release", "first", "second")
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await delete_prepared_skill_source_in_session(session, original) is SourceDeletionFailure.CHANGED
    assert await grants.grant(team, first) is True
    await preview_skills(snapshots, source, "next", "second")
    async with database.read_session() as session:
        reviewed = await prepare_delete_skill_source_in_session(session, source.id, source.configuration_version)
    assert isinstance(reviewed, SourceDeletionTarget)
    assert reviewed.grant_count == 1 and reviewed.pending != "none"
    assert await grants.revoke(team, first) is True
    assert await grants.grant(team, second) is True
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await delete_prepared_skill_source_in_session(session, reviewed) is SourceDeletionFailure.CHANGED
    assert await grants.list_for_group(team) == (second,)
    async with database.read_session() as session:
        current = await prepare_delete_skill_source_in_session(session, source.id, source.configuration_version)
    assert isinstance(current, SourceDeletionTarget)
    await preview_skills(snapshots, source, "different", "second")
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await delete_prepared_skill_source_in_session(session, current) is SourceDeletionFailure.CHANGED
        latest = await prepare_delete_skill_source_in_session(session, source.id, source.configuration_version)
        assert isinstance(latest, SourceDeletionTarget)
        assert await delete_prepared_skill_source_in_session(session, latest) is True
    assert await snapshots.read_source_state(str(source.id)) is None
    assert await grants.list_for_group(team) == ()
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await delete_prepared_skill_source_in_session(session, current) is SourceDeletionFailure.MISSING
