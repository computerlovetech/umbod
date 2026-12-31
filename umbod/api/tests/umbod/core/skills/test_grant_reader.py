from uuid import uuid4

import pytest

from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.support.groups import delete_group
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.groups import GroupDeleted, GroupInstance
from umbod.core.group_grants import AgentGrantTarget, Grant, GroupGrantTarget

from umbod.core.persistence import Database, TransactionMode, UpsertCommand
from umbod.core.skills.grant_reader import read_skill_grants
from umbod.core.group_grants.schema import GRANT_TABLE, GrantRow
from umbod.core.group_grants.store import canonical_resource_key
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillAction, SkillGrantFailure, SkillRef, SkillResource
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


@pytest.mark.asyncio
async def test_reader_lists_ordered_grants_for_only_the_requested_group_instance(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, source, "live", "review", "triage", "diagnose")
    group = await register_skill_group(database, "team")
    other = await register_skill_group(database, "other")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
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
        assert await read_skill_grants(
            session, AgentGrantTarget(kind="agent", agent_id=group.instance_id),
            registry=DEFAULT_TARGET_REGISTRY,
        ) == ()
        grants = await read_skill_grants(
            session, GroupGrantTarget(kind="group", instance_id=group.instance_id),
            registry=DEFAULT_TARGET_REGISTRY,
        )
    assert await service.list_for_group(other) == (SkillRef(source_id=source.id, name="triage"),)
    assert grants == tuple(
        Grant[SkillResource, SkillAction](
            target=GroupGrantTarget(kind="group", instance_id=group.instance_id),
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
async def test_group_service_ignores_orphan_grants_for_unregistered_instances(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    group = await register_skill_group(database, "team")
    assert await delete_group(database, group.group_id) == GroupDeleted()
    replacement = await register_skill_group(database, group.group_id)
    unregistered_ids = (group.instance_id, uuid4().hex)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for instance_id in unregistered_ids:
            orphan = GrantRow(
                target_kind="group",
                target_id=instance_id,
                resource_kind="skill",
                resource_scope=str(source.id),
                resource_key=canonical_resource_key(SkillResource(kind="skill", source_id=source.id, name="review")),
                action="use",
            )
            await session.upsert(
                GRANT_TABLE, UpsertCommand(key=orphan.key(), row=orphan)
            )

    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    for instance_id in unregistered_ids:
        stale = GroupInstance(group_id=group.group_id, instance_id=instance_id)
        assert await service.list_for_group(stale) is SkillGrantFailure.GROUP_NOT_FOUND
    assert await service.list_for_group(replacement) == ()
