from asyncio import CancelledError
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.support.connector_permissions import patch_group_permissions
from umbod.core.permissions.domain import ConnectorPermissionPatch, ConnectorPermissionUpdate
from tests.support.skill_grant_persistence import (
    preview_skills,
    publish_skills,
    register_skill_group,
)
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.groups import GroupInstance
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    PersistenceBusyError,
    PersistenceOperationError,
    ReadSession,
    TransactionMode,
)
from umbod.core.skills import SkillGrantFailure, SkillGrantService, SkillRef
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


@pytest.mark.parametrize("name", ["", "Triage", " triage", "triage*", "a/b", "a" * 65])
def test_skill_reference_requires_an_exact_valid_name(name: str) -> None:
    with pytest.raises(ValidationError):
        SkillRef(source_id=uuid4(), name=name)


def test_skill_reference_requires_a_uuid_and_is_immutable() -> None:
    with pytest.raises(ValidationError):
        SkillRef.model_validate({"source_id": "not-a-uuid", "name": "triage"})
    reference = SkillRef(source_id=uuid4(), name="triage")
    with pytest.raises(ValidationError):
        setattr(reference, "name", "review")


@pytest.mark.asyncio
async def test_grants_are_exact_group_and_source_scoped_unique_and_sorted(
    database: Database,
) -> None:
    first = await configure_skill_source(database)
    second = await configure_skill_source(database)
    group = await register_skill_group(database, " Team ")
    other = await register_skill_group(database, "team")
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, first, "first", "triage", "review")
    await publish_skills(snapshots, second, "second", "triage", "review")
    service: SkillGrantService = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    refs = (
        SkillRef(source_id=first.id, name="triage"),
        SkillRef(source_id=second.id, name="review"),
        SkillRef(source_id=first.id, name="review"),
    )
    expected = tuple(sorted(refs, key=lambda skill: (str(skill.source_id), skill.name)))
    for ref in reversed(expected):
        assert await service.grant(group, ref) is True
    assert await service.grant(group, refs[0]) is True

    assert await service.list_for_group(group) == expected
    assert await service.list_for_group(other) == ()
    impersonated = GroupInstance(group_id=other.group_id, instance_id=group.instance_id)
    assert (
        await service.grant(impersonated, refs[0]) is SkillGrantFailure.GROUP_NOT_FOUND
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state",
    ["unknown-source", "configured-only", "preview-only", "published-other-name"],
)
async def test_grant_requires_the_exact_published_skill(
    database: Database, state: str
) -> None:
    source = await configure_skill_source(database)
    group = await register_skill_group(database, "team")
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    source_id = uuid4() if state == "unknown-source" else source.id
    if state == "preview-only":
        await preview_skills(snapshots, source, "pending", "triage")
    elif state == "published-other-name":
        await publish_skills(snapshots, source, "live", "issue-triage")

    assert (
        await service.grant(group, SkillRef(source_id=source_id, name="triage"))
        is SkillGrantFailure.SKILL_NOT_PUBLISHED
    )
    assert await service.list_for_group(group) == ()


@pytest.mark.asyncio
async def test_unknown_group_takes_precedence_and_is_not_implicitly_registered(
    database: Database,
) -> None:
    group = GroupInstance(group_id="unregistered", instance_id=uuid4().hex)
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    absent = SkillRef(source_id=uuid4(), name="triage")

    assert await service.grant(group, absent) is SkillGrantFailure.GROUP_NOT_FOUND
    assert await service.revoke(group, absent) is SkillGrantFailure.GROUP_NOT_FOUND
    assert await service.list_for_group(group) is SkillGrantFailure.GROUP_NOT_FOUND
    assert await create_group_management(database).list_groups() == ()


@pytest.mark.asyncio
async def test_revoking_twice_preserves_unrelated_skill_grants_and_connector_permissions(
    database: Database,
) -> None:
    source = await configure_skill_source(database)
    group = await register_skill_group(database, "team")
    await publish_skills(
        DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "live", "triage", "review"
    )
    permissions = await create_group_permission_store(database)
    await patch_group_permissions(database, group, ConnectorPermissionPatch(
        connectors=(ConnectorPermissionUpdate("unrelated", "enabled"),), capabilities=(),
    ))
    previous = await permissions.list_group_permissions(group.group_id)
    assert previous.connector_ids == ("unrelated",)
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    triage = SkillRef(source_id=source.id, name="triage")
    review = SkillRef(source_id=source.id, name="review")
    assert await service.grant(group, triage) is True
    assert await service.grant(group, review) is True

    assert await service.revoke(group, triage) is True
    assert await service.revoke(group, triage) is True
    assert await service.list_for_group(group) == (review,)
    assert await permissions.list_group_permissions(group.group_id) == previous


@pytest.mark.asyncio
async def test_grant_list_distinguishes_storage_failure_from_absence(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = await register_skill_group(database, "team")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)

    def unavailable() -> AbstractAsyncContextManager[ReadSession]:
        raise PersistenceOperationError("read failed")

    with monkeypatch.context() as unavailable_store:
        unavailable_store.setattr(database, "read_session", unavailable)
        assert (
            await service.list_for_group(group) is SkillGrantFailure.STORAGE_UNAVAILABLE
        )
    assert await service.list_for_group(group) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["grant", "revoke"])
@pytest.mark.parametrize(
    "failure_type", [PersistenceBusyError, RuntimeError, CancelledError]
)
async def test_grant_mutations_do_not_report_success_when_the_transaction_fails(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    failure_type: type[BaseException],
) -> None:
    source = await configure_skill_source(database)
    await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "live", "triage")
    group = await register_skill_group(database, "team")
    ref = SkillRef(source_id=source.id, name="triage")
    service = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    if operation == "revoke":
        assert await service.grant(group, ref) is True
    previous = await service.list_for_group(group)
    mutate = service.revoke if operation == "revoke" else service.grant
    session = database.session
    failure = failure_type("transaction did not finish")

    @asynccontextmanager
    async def failing_session(
        *, mode: TransactionMode
    ) -> AsyncIterator[DatabaseSession]:
        async with session(mode=mode) as transaction:
            yield transaction
            raise failure

    with monkeypatch.context() as failing:
        failing.setattr(database, "session", failing_session)
        if isinstance(failure, PersistenceBusyError):
            assert await mutate(group, ref) is SkillGrantFailure.STORAGE_UNAVAILABLE
        else:
            with pytest.raises(failure_type, check=lambda caught: caught is failure):
                await mutate(group, ref)

    assert await service.list_for_group(group) == previous
