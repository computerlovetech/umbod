import pytest

from tests.support.skill_grant_persistence import preview_skills, publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.persistence import Database
from umbod.core.skills import SkillRef
from umbod.core.skills.deletion import SkillSourceDeletion, SourceDeletionFailure, SourceDeletionTarget
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


@pytest.mark.asyncio
async def test_source_deletion_rechecks_publication_and_exact_grants_before_cleanup(database: Database) -> None:
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database)
    deletion = SkillSourceDeletion(database)
    grants = DatabaseSkillGrantService(database)
    team = await register_skill_group(database, "team")
    first = SkillRef(source_id=source.id, name="first")
    second = SkillRef(source_id=source.id, name="second")
    original = await deletion.prepare(source.id, source.configuration_version)
    assert isinstance(original, SourceDeletionTarget)
    await publish_skills(snapshots, source, "release", "first", "second")
    assert await deletion.delete(original) is SourceDeletionFailure.CHANGED
    assert await grants.grant(team, first) is True
    await preview_skills(snapshots, source, "next", "second")
    reviewed = await deletion.prepare(source.id, source.configuration_version)
    assert isinstance(reviewed, SourceDeletionTarget)
    assert reviewed.grant_count == 1 and reviewed.pending != "none"
    assert await grants.revoke(team, first) is True
    assert await grants.grant(team, second) is True
    assert await deletion.delete(reviewed) is SourceDeletionFailure.CHANGED
    assert await grants.list_for_group(team) == (second,)
    current = await deletion.prepare(source.id, source.configuration_version)
    assert isinstance(current, SourceDeletionTarget)
    assert await deletion.delete(current) is True
    assert await snapshots.read_source_state(str(source.id)) is None
    assert await grants.list_for_group(team) == ()
    assert await deletion.delete(current) is SourceDeletionFailure.CHANGED
