from asyncio import Event, create_task, gather, wait_for
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

import pytest

from tests.support.skill_grant_persistence import (
    preview_skills,
    publish_skills,
    register_skill_group,
)
from tests.support.skill_snapshot_persistence import configure_skill_source, delete_skill_source
from tests.support.groups import delete_group
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.groups import GroupDeleted
from umbod.core.groups import GroupInUse, UpdateGroupMetadata
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    DeleteQuery,
    PersistenceOperationError,
    Table,
    TransactionMode,
)
from umbod.core.persistence.query import KeyT, RowT
from umbod.core.skills import (
    PublishedSkillSnapshot,
    SkillGrantFailure,
    SkillImportConflict,
    SkillRef,
    SkillSourceState,
)
from umbod.core.skills.configuration import (
    ConfiguredSkillSource,
    SkillSourceConfigurationFailure,
    SkillSourceVersionConflict,
)
from umbod.core.skills.deletion import SourceDeletionFailure
from umbod.core.group_grants import GrantAddition, GroupGrantTarget
from umbod.core.group_grants.schema import GRANT_TABLE
from umbod.core.group_grants.store import DatabaseGrantStore
from umbod.core.skills.grant_cleanup import prune_skill_grants, source_grants
from umbod.core.skills.grant_reader import SkillGrant
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.schema import SKILL_SOURCE_TABLE
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repository_url", "https://github.com/owner/other"),
        ("ref", "other"),
        ("directory", "new/skills"),
    ],
)
async def test_selector_replacement_clears_grants_without_transferring_them(
    database: Database, field: str, value: str
) -> None:
    config = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    published = await publish_skills(snapshots, source, "live", "triage")
    group = await register_skill_group(database, "team")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    ref = SkillRef(source_id=source.id, name="triage")
    assert await service.grant(group, ref) is True
    updated_config = type(source.source.config).model_validate(
        source.source.config.model_dump() | {field: value}
    )
    replacement = source.source.model_copy(update={"config": updated_config})

    updated = await config.replace(source.id, source.configuration_version, replacement)

    assert isinstance(updated, ConfiguredSkillSource)
    state = await snapshots.read_source_state(str(source.id))
    assert isinstance(state, SkillSourceState)
    assert state.published == published
    assert await service.list_for_group(group) == ()
    assert await service.grant(group, ref) is SkillGrantFailure.PUBLICATION_NOT_CURRENT
    await publish_skills(snapshots, updated, "replacement", "triage")
    assert await service.list_for_group(group) == ()
    assert await service.grant(group, ref) is True


@pytest.mark.asyncio
async def test_reverting_a_selector_before_approval_does_not_restore_grants(
    database: Database,
) -> None:
    config = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, source, "live", "triage")
    group = await register_skill_group(database, "team")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    ref = SkillRef(source_id=source.id, name="triage")
    assert await service.grant(group, ref) is True
    replacement = source.source.model_copy(
        update={"config": source.source.config.model_copy(update={"ref": "next"})}
    )
    stale = await config.replace(
        source.id, source.configuration_version + 1, replacement
    )
    assert isinstance(stale, SkillSourceVersionConflict)
    assert await service.list_for_group(group) == (ref,)

    updated = await config.replace(source.id, source.configuration_version, replacement)
    assert isinstance(updated, ConfiguredSkillSource)
    reverted = await config.replace(
        source.id, updated.configuration_version, source.source
    )

    assert isinstance(reverted, ConfiguredSkillSource)
    assert await service.grant(group, ref) is SkillGrantFailure.PUBLICATION_NOT_CURRENT
    await publish_skills(snapshots, reverted, "live", "triage")
    assert await service.list_for_group(group) == ()


@pytest.mark.asyncio
async def test_non_selector_edit_preserves_grants_but_pauses_new_grants(
    database: Database,
) -> None:
    config = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    group = await register_skill_group(database, "team")
    await publish_skills(snapshots, source, "live", "triage", "review")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    triage = SkillRef(source_id=source.id, name="triage")
    review = SkillRef(source_id=source.id, name="review")
    assert await service.grant(group, triage) is True

    assert (
        await config.replace(source.id, source.configuration_version, source.source)
        == source
    )
    updated = await config.replace(
        source.id,
        source.configuration_version,
        source.source.model_copy(update={"name": "New label"}),
    )

    assert isinstance(updated, ConfiguredSkillSource)
    assert await service.grant(group, triage) is True
    assert (
        await service.grant(group, review) is SkillGrantFailure.PUBLICATION_NOT_CURRENT
    )
    assert await service.list_for_group(group) == (triage,)
    await publish_skills(snapshots, updated, "updated", "triage", "review")
    assert await service.list_for_group(group) == (triage,)
    assert await service.grant(group, review) is True


@pytest.mark.asyncio
async def test_approval_preserves_continuing_names_and_prunes_removed_names_for_every_group(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, source, "live", "triage", "review")
    one = await register_skill_group(database, "one")
    two = await register_skill_group(database, "two")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    triage = SkillRef(source_id=source.id, name="triage")
    review = SkillRef(source_id=source.id, name="review")
    renamed = SkillRef(source_id=source.id, name="issue-triage")
    assert await service.grant(one, triage) is True
    assert await service.grant(two, triage) is True
    assert await service.grant(one, review) is True

    preview = await preview_skills(
        snapshots, source, "changed", "issue-triage", "review"
    )

    assert await service.list_for_group(one) == (review, triage)
    assert await service.grant(one, renamed) is SkillGrantFailure.SKILL_NOT_PUBLISHED
    assert (
        await snapshots.approve_candidate(str(source.id), "stale")
        is SkillImportConflict.CANDIDATE_NOT_PENDING
    )
    assert await service.list_for_group(two) == (triage,)
    assert isinstance(
        await snapshots.approve_candidate(str(source.id), preview.candidate_id),
        PublishedSkillSnapshot,
    )
    assert await service.list_for_group(one) == (review,)
    assert await service.list_for_group(two) == ()
    await publish_skills(snapshots, source, "live", "triage", "review")
    assert await service.list_for_group(one) == (review,)
    assert await service.grant(one, triage) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "batches"), [(0, []), (199, [199]), (200, [200]), (201, [200, 1])])
async def test_pruning_unpublished_names_batches_only_obsolete_keys(
    database: Database, monkeypatch: pytest.MonkeyPatch, size: int, batches: list[int]
) -> None:
    source = await configure_skill_source(database)
    group = await register_skill_group(database, "team")
    target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = DatabaseGrantStore(session, "skill", SkillGrant, registry=DEFAULT_TARGET_REGISTRY)
        grants = tuple(
            SkillGrant(
                target=target,
                resource=SkillRef(source_id=source.id, name=f"item-{index}").as_resource(),
                action="use",
            ) for index in range(size + 1)
        )
        assert await store.add_many(grants) is GrantAddition.STORED
        removed: list[int] = []
        delete = session.delete

        async def record(table: Table[RowT, KeyT], query: DeleteQuery[RowT]) -> int:
            count = await delete(table, query)
            if table.identity == GRANT_TABLE.identity:
                removed.append(count)
            return count

        monkeypatch.setattr(session, "delete", record)
        await prune_skill_grants(session, str(source.id), frozenset({"item-0"}), registry=DEFAULT_TARGET_REGISTRY)
        assert removed == batches
        assert await source_grants(session, source.id, registry=DEFAULT_TARGET_REGISTRY) == grants[:1]


@pytest.mark.asyncio
async def test_source_deletion_prunes_only_its_grants_and_reregistration_cannot_restore_them(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    other = await configure_skill_source(database)
    group = await register_skill_group(database, "team")
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, source, "live", "triage")
    await publish_skills(snapshots, other, "live", "triage")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    removed = SkillRef(source_id=source.id, name="triage")
    retained = SkillRef(source_id=other.id, name="triage")
    assert await service.grant(group, removed) is True
    assert await service.grant(group, retained) is True
    config = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await delete_skill_source(database, source.id, source.configuration_version + 1) is SourceDeletionFailure.CHANGED
    before_deletion = await service.list_for_group(group)
    assert isinstance(before_deletion, tuple)
    assert set(before_deletion) == {removed, retained}

    assert await delete_skill_source(database, source.id, source.configuration_version) is True
    replacement = await config.create(source.source)
    assert isinstance(replacement, ConfiguredSkillSource)
    assert replacement.id != source.id
    await publish_skills(snapshots, replacement, "live", "triage")

    assert await service.list_for_group(group) == (retained,)
    assert await service.revoke(group, removed) is True


@pytest.mark.asyncio
async def test_group_deletion_requires_revoke_and_old_instance_cannot_target_new_group(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    group = await register_skill_group(database, "team")
    await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "live", "triage")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    ref = SkillRef(source_id=source.id, name="triage")
    assert await service.grant(group, ref) is True

    assert await delete_group(database, group.group_id) == GroupInUse()
    assert await service.revoke(group, ref) is True
    assert await delete_group(database, group.group_id) == GroupDeleted()
    replacement = await register_skill_group(database, group.group_id)

    assert replacement.instance_id != group.instance_id
    assert await service.list_for_group(replacement) == ()
    assert await service.grant(group, ref) is SkillGrantFailure.GROUP_NOT_FOUND
    assert await service.revoke(group, ref) is SkillGrantFailure.GROUP_NOT_FOUND
    assert await service.list_for_group(group) is SkillGrantFailure.GROUP_NOT_FOUND


@pytest.mark.asyncio
async def test_group_metadata_update_preserves_grants(database: Database) -> None:
    source = await configure_skill_source(database)
    group = await register_skill_group(database, "team")
    await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "live", "triage")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    ref = SkillRef(source_id=source.id, name="triage")
    assert await service.grant(group, ref) is True

    await create_group_management(database).update_group_metadata(
        group.group_id,
        UpdateGroupMetadata(label="Renamed", description="New", expected_revision=1),
    )

    assert await service.list_for_group(group) == (ref,)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["approve", "replace", "delete", "missing_row"])
async def test_cleanup_failure_preserves_source_pending_and_grants(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    operation: Literal["approve", "replace", "delete", "missing_row"],
) -> None:
    config = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    published = await publish_skills(snapshots, source, "live", "triage", "review")
    group = await register_skill_group(database, "team")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    ref = SkillRef(source_id=source.id, name="triage")
    assert await service.grant(group, ref) is True
    pending = await preview_skills(snapshots, source, "remove", "review")
    session = database.session

    @asynccontextmanager
    async def failing_session(
        *, mode: TransactionMode
    ) -> AsyncIterator[DatabaseSession]:
        async with session(mode=mode) as transaction:
            delete = transaction.delete

            async def fail_cleanup(
                table: Table[RowT, KeyT], query: DeleteQuery[RowT]
            ) -> int:
                deleted = await delete(table, query)
                if operation == "missing_row" and table.identity == SKILL_SOURCE_TABLE.identity:
                    return 0
                if table.identity == GRANT_TABLE.identity:
                    raise PersistenceOperationError("prune failed")
                return deleted

            monkeypatch.setattr(transaction, "delete", fail_cleanup)
            yield transaction

    with monkeypatch.context() as failing:
        failing.setattr(database, "session", failing_session)
        match operation:
            case "approve":
                result = await snapshots.approve_candidate(
                    str(source.id), pending.candidate_id
                )
                assert result is SkillImportConflict.STORAGE_UNAVAILABLE
            case "replace":
                replacement = source.source.model_copy(
                    update={
                        "config": source.source.config.model_copy(
                            update={"ref": "next"}
                        )
                    }
                )
                result = await config.replace(
                    source.id, source.configuration_version, replacement
                )
                assert result is SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE
            case "delete" | "missing_row":
                expected = "prune failed" if operation == "delete" else "Failed to remove reviewed skill source"
                with pytest.raises(PersistenceOperationError, match=expected):
                    await delete_skill_source(database, source.id, source.configuration_version)

    assert await config.get(source.id) == source
    state = await snapshots.read_source_state(str(source.id))
    assert isinstance(state, SkillSourceState)
    assert state.published == published
    assert await service.list_for_group(group) == (ref,)
    assert isinstance(
        await snapshots.approve_candidate(str(source.id), pending.candidate_id),
        PublishedSkillSnapshot,
    )
    assert await service.list_for_group(group) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("grant_first", [True, False])
@pytest.mark.parametrize(
    "operation", ["approve", "replace", "delete_source", "delete_group"]
)
async def test_grants_and_lifecycle_operations_have_only_serialized_outcomes(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    grant_first: bool,
    operation: Literal["approve", "replace", "delete_source", "delete_group"],
) -> None:
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, source, "live", "triage")
    pending = await preview_skills(snapshots, source, "empty")
    group = await register_skill_group(database, "team")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    ref = SkillRef(source_id=source.id, name="triage")
    session = database.session
    first_exiting, second_started = Event(), Event()

    @asynccontextmanager
    async def coordinated_session(
        *, mode: TransactionMode
    ) -> AsyncIterator[DatabaseSession]:
        assert mode is TransactionMode.SERIALIZED_WRITE
        first = not first_exiting.is_set()
        if not first:
            second_started.set()
        async with session(mode=mode) as transaction:
            yield transaction
            if first:
                first_exiting.set()
                await second_started.wait()

    config = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)

    replacement = source.source.model_copy(
        update={"config": source.source.config.model_copy(update={"ref": "next"})}
    )

    async def change() -> object:
        match operation:
            case "approve":
                return await snapshots.approve_candidate(
                    str(source.id), pending.candidate_id
                )
            case "replace":
                return await config.replace(
                    source.id, source.configuration_version, replacement
                )
            case "delete_source":
                return await delete_skill_source(database, source.id, source.configuration_version)
            case "delete_group":
                return await delete_group(database, group.group_id)

    with monkeypatch.context() as coordinated:
        coordinated.setattr(database, "session", coordinated_session)
        first = create_task(service.grant(group, ref) if grant_first else change())
        try:
            await wait_for(first_exiting.wait(), 5)
            second = change() if grant_first else service.grant(group, ref)
            outcomes = await wait_for(gather(first, second), 5)
        finally:
            if not first.done():
                first.cancel()
                await gather(first, return_exceptions=True)

    grant, lifecycle = outcomes if grant_first else reversed(outcomes)
    match operation:
        case "approve":
            assert isinstance(lifecycle, PublishedSkillSnapshot)
            assert grant is (
                True if grant_first else SkillGrantFailure.SKILL_NOT_PUBLISHED
            )
        case "replace":
            assert isinstance(lifecycle, ConfiguredSkillSource)
            assert grant is (
                True if grant_first else SkillGrantFailure.PUBLICATION_NOT_CURRENT
            )
        case "delete_source":
            assert lifecycle is True
            assert grant is (
                True if grant_first else SkillGrantFailure.SKILL_NOT_PUBLISHED
            )
        case "delete_group":
            if grant_first:
                assert (grant, lifecycle) == (True, GroupInUse())
                assert await service.list_for_group(group) == (ref,)
            else:
                assert grant is SkillGrantFailure.GROUP_NOT_FOUND
                assert lifecycle == GroupDeleted()
                assert (
                    await service.list_for_group(group)
                    is SkillGrantFailure.GROUP_NOT_FOUND
                )
            return
    assert await service.list_for_group(group) == ()
    assert await delete_group(database, group.group_id) == GroupDeleted()
