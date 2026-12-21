from uuid import uuid4

import pytest

from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.support.groups import delete_group
from umbod.core.groups import GroupDeleted
from umbod.core.group_grants import GroupGrant

from umbod.core.persistence import Database, TransactionMode, UpsertCommand
from umbod.core.skills.grant_reader import resolve_skill_group_grant_reader
from umbod.core.skills.grant_schema import SKILL_GROUP_GRANT_TABLE, SkillGroupGrantRow
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillAction, SkillRef, SkillResource
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


@pytest.mark.asyncio
async def test_legacy_reader_lists_ordered_grants_for_only_the_requested_group_instance(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database)
    await publish_skills(snapshots, source, "live", "review", "triage", "diagnose")
    group = await register_skill_group(database, "team")
    other = await register_skill_group(database, "other")
    service = DatabaseSkillGrantService(database)
    assert (
        await service.grant(group, SkillRef(source_id=source.id, name="review")) is True
    )
    assert (
        await service.grant(group, SkillRef(source_id=source.id, name="diagnose"))
        is True
    )
    assert (
        await service.grant(other, SkillRef(source_id=source.id, name="triage")) is True
    )

    async with database.read_session() as session:
        resolved = await resolve_skill_group_grant_reader(session, group.group_id)
        assert resolved is not None
        current_group, reader = resolved
        assert current_group == group
        grants = await reader.list_for_group(group.instance_id)
        assert await reader.list_for_group(other.instance_id) == ()

    assert grants == tuple(
        GroupGrant[SkillResource, SkillAction](
            group_instance_id=group.instance_id,
            resource=SkillResource(kind="skill", source_id=source.id, name=name),
            action="use",
        )
        for name in ("diagnose", "review")
    )
    assert grants[0].resource.canonical_identity_fields() == {
        "source_id": str(source.id),
        "name": "diagnose",
    }


@pytest.mark.asyncio
async def test_legacy_reader_ignores_orphan_grants_for_unregistered_instances(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    group = await register_skill_group(database, "team")
    assert await delete_group(database, group.group_id) == GroupDeleted()
    replacement = await register_skill_group(database, group.group_id)
    unregistered_ids = (group.instance_id, uuid4().hex)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for instance_id in unregistered_ids:
            orphan = SkillGroupGrantRow(
                source_id=str(source.id),
                skill_name="review",
                group_instance_id=instance_id,
            )
            await session.upsert(
                SKILL_GROUP_GRANT_TABLE, UpsertCommand(key=orphan, row=orphan)
            )

    async with database.read_session() as session:
        resolved = await resolve_skill_group_grant_reader(session, group.group_id)
        assert resolved is not None
        current_group, resolved_reader = resolved
        assert current_group == replacement
        for instance_id in unregistered_ids:
            assert await resolved_reader.list_for_group(instance_id) == ()
        assert await resolved_reader.list_for_group(replacement.instance_id) == ()
