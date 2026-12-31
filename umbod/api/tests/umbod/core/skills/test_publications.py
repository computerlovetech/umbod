from uuid import UUID, uuid4

import pytest

from tests.support.skill_grant_persistence import (
    group_skill_caller,
    preview_skills,
    publish_skills,
    register_skill_group,
)
from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    preview_skill_snapshot,
    skill_source_snapshot,
)
from tests.support.groups import delete_group
from umbod.core.groups import GroupDeleted
from umbod.core.groups import GroupInstance

from umbod.core.persistence import (
    Database,
    PersistenceDecodingError,
    TransactionMode,
    UpsertCommand,
)
from umbod.core.skills import (
    AuthorizedPublishedSkill,
    DatabasePublishedSkillReader,
    PublishedSkillReader,
    PublishedSkillSnapshot,
    SkillRef,
)
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.group_grants.schema import GRANT_TABLE, GrantRow
from umbod.core.group_grants.store import canonical_resource_key
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.snapshot_schema import (
    PUBLISHED_SKILL_SNAPSHOT_TABLE,
    PublishedSkillSnapshotRow,
)
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


async def _seed_corrupt_publication(database: Database, source_id: UUID) -> None:
    row = PublishedSkillSnapshotRow.model_construct(
        source_id=str(source_id),
        configuration_version=1,
        publication_version=0,
        snapshot=skill_source_snapshot("corrupt"),
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(
            PUBLISHED_SKILL_SNAPSHOT_TABLE, UpsertCommand(key=row, row=row)
        )


async def _seed_stale_grants(
    database: Database, group: GroupInstance, *skills: SkillRef
) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for skill in skills:
            row = GrantRow(
                target_kind="group",
                target_id=group.instance_id,
                resource_kind="skill",
                resource_scope=str(skill.source_id),
                resource_key=canonical_resource_key(skill.as_resource()),
                action="use",
            )
            await session.upsert(
                GRANT_TABLE, UpsertCommand(key=row.key(), row=row)
            )


@pytest.mark.asyncio
async def test_returns_exact_published_content_while_replacement_is_pending(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    store = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    preview = await preview_skill_snapshot(store, source, "live")
    published = await store.approve_candidate(str(source.id), preview.candidate_id)
    assert isinstance(published, PublishedSkillSnapshot)
    group = await register_skill_group(database, "team")
    ref = SkillRef(source_id=source.id, name="triage")
    assert await DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY).grant(group, ref) is True
    await preview_skills(store, source, "pending", "triage", "pending-only")
    reader: PublishedSkillReader = DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY)

    result = await reader.list_for_caller(group_skill_caller(group.group_id))

    assert result == (
        AuthorizedPublishedSkill(
            source_id=source.id, skill=published.snapshot.skills[0]
        ),
    )


@pytest.mark.asyncio
async def test_unions_only_exact_source_and_name_grants_from_effective_groups(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    other = await configure_skill_source(database)
    store = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    first = await publish_skills(store, source, "first", "triage", "review", "diagnose")
    second = await publish_skills(store, other, "second", "review", "triage")
    await _seed_corrupt_publication(database, uuid4())
    team = await register_skill_group(database, "team")
    partner = await register_skill_group(database, "partner")
    outsider = await register_skill_group(database, "outsider")
    grants = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    triage = SkillRef(source_id=source.id, name="triage")
    assert await grants.grant(team, triage) is True
    assert await grants.grant(partner, triage) is True
    review = SkillRef(source_id=other.id, name="review")
    diagnose = SkillRef(source_id=source.id, name="diagnose")
    assert await grants.grant(partner, review) is True
    assert await grants.grant(outsider, diagnose) is True
    caller = group_skill_caller("team", "unregistered", "partner", "team")
    reader: PublishedSkillReader = DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY)

    result = await reader.list_for_caller(caller)

    assert len(result) == 2
    assert set(result) == {
        AuthorizedPublishedSkill(source_id=source.id, skill=first.snapshot.skills[0]),
        AuthorizedPublishedSkill(source_id=other.id, skill=second.snapshot.skills[0]),
    }


@pytest.mark.asyncio
async def test_ignores_grants_without_an_exact_published_target(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    pending_only = await configure_skill_source(database)
    store = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(store, source, "live", "triage")
    await preview_skills(store, source, "pending", "triage", "review")
    await preview_skills(store, pending_only, "unpublished", "triage")
    group = await register_skill_group(database, "team")
    await _seed_stale_grants(
        database,
        group,
        SkillRef(source_id=source.id, name="review"),
        SkillRef(source_id=pending_only.id, name="triage"),
    )
    reader: PublishedSkillReader = DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY)

    assert await reader.list_for_caller(group_skill_caller(group.group_id)) == ()


@pytest.mark.asyncio
async def test_rechecks_revoked_grants_on_the_next_read(database: Database) -> None:
    source = await configure_skill_source(database)
    await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "live", "triage")
    group = await register_skill_group(database, "team")
    grants = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    ref = SkillRef(source_id=source.id, name="triage")
    assert await grants.grant(group, ref) is True
    caller = group_skill_caller(group.group_id)
    reader: PublishedSkillReader = DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await reader.list_for_caller(caller)

    assert await grants.revoke(group, ref) is True

    assert await reader.list_for_caller(caller) == ()


@pytest.mark.asyncio
async def test_does_not_inherit_grants_from_a_previous_group_instance(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "live", "triage")
    previous = await register_skill_group(database, "team")
    assert (
        await delete_group(database, previous.group_id) == GroupDeleted()
    )
    await register_skill_group(database, previous.group_id)
    await _seed_stale_grants(
        database, previous, SkillRef(source_id=source.id, name="triage")
    )
    reader: PublishedSkillReader = DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY)

    assert await reader.list_for_caller(group_skill_caller(previous.group_id)) == ()


@pytest.mark.asyncio
async def test_propagates_storage_failure_when_a_granted_publication_is_corrupt(
    database: Database,
) -> None:
    source_id = uuid4()
    await _seed_corrupt_publication(database, source_id)
    group = await register_skill_group(database, "team")
    await _seed_stale_grants(
        database, group, SkillRef(source_id=source_id, name="triage")
    )
    reader: PublishedSkillReader = DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY)

    with pytest.raises(PersistenceDecodingError):
        await reader.list_for_caller(group_skill_caller(group.group_id))
