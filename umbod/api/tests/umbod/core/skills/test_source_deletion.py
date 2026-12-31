from collections.abc import Sequence

import pytest

from tests.umbod.core.permissions.connector_grants.service_target import ServiceAdapter, service_registry
from umbod.core.group_grants import GrantAddition, GroupGrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.group_grants.schema import GRANT_TABLE
from umbod.core.group_grants.store import DatabaseGrantStore
from umbod.core.persistence import Query, Table
from umbod.core.persistence.ports import KeyT, ResultT, RowT
from umbod.core.skills.grant_reader import SkillGrant
from umbod.core.skills.grant_cleanup import source_grants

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
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    grants = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    team = await register_skill_group(database, "team")
    first = SkillRef(source_id=source.id, name="first")
    second = SkillRef(source_id=source.id, name="second")
    async with database.read_session() as session:
        original = await prepare_delete_skill_source_in_session(session, source.id, source.configuration_version, registry=DEFAULT_TARGET_REGISTRY)
    assert isinstance(original, SourceDeletionTarget)
    await publish_skills(snapshots, source, "release", "first", "second")
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await delete_prepared_skill_source_in_session(session, original, registry=DEFAULT_TARGET_REGISTRY) is SourceDeletionFailure.CHANGED
    assert await grants.grant(team, first) is True
    await preview_skills(snapshots, source, "next", "second")
    async with database.read_session() as session:
        reviewed = await prepare_delete_skill_source_in_session(session, source.id, source.configuration_version, registry=DEFAULT_TARGET_REGISTRY)
    assert isinstance(reviewed, SourceDeletionTarget)
    assert reviewed.grant_count == 1 and reviewed.pending != "none"
    assert await grants.revoke(team, first) is True
    assert await grants.grant(team, second) is True
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await delete_prepared_skill_source_in_session(session, reviewed, registry=DEFAULT_TARGET_REGISTRY) is SourceDeletionFailure.CHANGED
    assert await grants.list_for_group(team) == (second,)
    async with database.read_session() as session:
        current = await prepare_delete_skill_source_in_session(session, source.id, source.configuration_version, registry=DEFAULT_TARGET_REGISTRY)
    assert isinstance(current, SourceDeletionTarget)
    await preview_skills(snapshots, source, "different", "second")
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await delete_prepared_skill_source_in_session(session, current, registry=DEFAULT_TARGET_REGISTRY) is SourceDeletionFailure.CHANGED
        latest = await prepare_delete_skill_source_in_session(session, source.id, source.configuration_version, registry=DEFAULT_TARGET_REGISTRY)
        assert isinstance(latest, SourceDeletionTarget)
        assert await delete_prepared_skill_source_in_session(session, latest, registry=DEFAULT_TARGET_REGISTRY) is True
    assert await snapshots.read_source_state(str(source.id)) is None
    assert await grants.list_for_group(team) == ()
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await delete_prepared_skill_source_in_session(session, current, registry=DEFAULT_TARGET_REGISTRY) is SourceDeletionFailure.MISSING


@pytest.mark.asyncio
@pytest.mark.parametrize("unrelated", [0, 500])
async def test_deletion_reads_only_unpublished_source_evidence_once_per_review(
    database: Database, monkeypatch: pytest.MonkeyPatch, unrelated: int
) -> None:
    source = await configure_skill_source(database)
    other = await configure_skill_source(database)
    group = await register_skill_group(database, "team")
    team = GroupGrantTarget(kind="group", instance_id=group.instance_id)
    adapter = ServiceAdapter()
    registry = service_registry(adapter)
    service = await adapter.create(database, team.target_id, ())
    resource = SkillRef(source_id=source.id, name="item-0").as_resource()
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = DatabaseGrantStore(session, "skill", SkillGrant, registry=registry)
        for target in (service, team):
            grant = SkillGrant(target=target, resource=resource, action="use")
            assert await store.add(grant) is GrantAddition.STORED
        if unrelated:
            assert await store.add_many(tuple(
                SkillGrant(
                    target=team,
                    resource=SkillRef(source_id=other.id, name=f"item-{index}").as_resource(),
                    action="use",
                ) for index in range(unrelated)
            )) is GrantAddition.STORED

    returned: list[int] = []
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        find_many = session.find_many

        async def record(
            table: Table[RowT, KeyT], query: Query[RowT, ResultT]
        ) -> Sequence[ResultT]:
            rows = await find_many(table, query)
            if table.identity == GRANT_TABLE.identity:
                returned.append(len(rows))
            return rows

        monkeypatch.setattr(session, "find_many", record)
        reviewed = await prepare_delete_skill_source_in_session(
            session, source.id, source.configuration_version, registry=registry
        )
        assert isinstance(reviewed, SourceDeletionTarget)
        assert reviewed.grant_count == 2
        assert returned == [2]
        assert await delete_prepared_skill_source_in_session(session, reviewed, registry=registry) is True
        assert returned == [2, 2]

    async with database.read_session() as session:
        assert await source_grants(session, source.id, registry=registry) == ()
        assert len(await source_grants(session, other.id, registry=registry)) == unrelated
