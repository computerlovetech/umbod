from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import TypeAdapter, ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.support.groups import delete_group
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.groups import GroupDeleted
from umbod.core.administrator import (
    AdministratorAccess,
    AdministratorAccessDenied,
)
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.grants.assignments import (
    AdministratorGrantWriteFailure,
    ExplicitGroupGrantAssignment,
    GroupGrantAssignment,
)
from umbod.core.administrator.grants.group_grants import (
    DatabaseAdministratorGrantReader,
)
from umbod.core.administrator.grants.patches import SkillGrantPatch, SkillTarget
from umbod.core.administrator.grants.policy_changes import GroupGrantOperations
from umbod.core.filesystem.namespaces import NamespaceGroupAccessPatcher
from umbod.core.permissions.ports import ExistingGroupPermissionPatcher
from umbod.core.groups import GroupInUse, GroupInstance
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    PersistenceOperationError,
    TransactionMode,
)
from umbod.core.skills import SkillGrantService, SkillRef
from umbod.core.skills.configuration import ConfiguredSkillSource
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillResource
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore


pytestmark = pytest.mark.asyncio
_ADMIN = AdministratorPrincipal(memberships=("ops",))
type Mutation = Literal["grant", "revoke"]


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture
async def published_source(database: Database) -> ConfiguredSkillSource:
    source = await configure_skill_source(database)
    await publish_skills(
        DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "live", "triage", "review"
    )
    return source


def _operations(skills: SkillGrantService) -> GroupGrantOperations:
    return GroupGrantOperations(
        access=AdministratorAccess("ops"),
        skills=skills,
        connectors=AsyncMock(spec=ExistingGroupPermissionPatcher),
        namespaces=AsyncMock(spec=NamespaceGroupAccessPatcher),
    )


def _patch(operation: Mutation, skill: SkillRef) -> SkillGrantPatch:
    return SkillGrantPatch(
        operation=operation,
        resource=SkillTarget(kind="skill", source_id=skill.source_id, name=skill.name),
        action="use",
    )


def _skill_assignment(skill: SkillRef) -> ExplicitGroupGrantAssignment:
    return GroupGrantAssignment[SkillResource, Literal["use"]](
        resource=SkillResource(
            kind="skill", source_id=skill.source_id, name=skill.name
        ),
        action="use",
    )


def _unregistered_group() -> GroupInstance:
    return GroupInstance(group_id="team", instance_id=uuid4().hex)


async def test_exact_skill_grant_round_trips_through_the_reader_without_affecting_other_grants(
    database: Database, published_source: ConfiguredSkillSource
) -> None:
    group = await register_skill_group(database, "team")
    other_group = await register_skill_group(database, "other")
    second_source = await configure_skill_source(database)
    await publish_skills(
        DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), second_source, "second", "triage"
    )
    target = SkillRef(source_id=published_source.id, name="triage")
    other_skill = SkillRef(source_id=published_source.id, name="review")
    same_name = SkillRef(source_id=second_source.id, name=target.name)
    skills = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await skills.grant(group, other_skill) is True
    assert await skills.grant(group, same_name) is True
    assert await skills.grant(other_group, target) is True
    changes = _operations(skills)
    reader = DatabaseAdministratorGrantReader(database, registry=DEFAULT_TARGET_REGISTRY)
    assignment = _skill_assignment(target)

    assert await changes.apply(_ADMIN, group, _patch("grant", target)) == "applied"
    assert await changes.apply(_ADMIN, group, _patch("grant", target)) == "applied"

    listed = (await reader.read_group_grant_snapshot(group.group_id, "skill")).assignments.grants
    (listed_target,) = (grant for grant in listed if grant == assignment)
    assert isinstance(listed_target.resource, SkillResource)
    revoke = _patch("revoke", listed_target.resource.reference())
    seen_by_skills = await skills.list_for_group(group)
    assert isinstance(seen_by_skills, tuple)
    assert set(seen_by_skills) == {target, other_skill, same_name}

    assert await changes.apply(_ADMIN, group, revoke) == "applied"
    assert await changes.apply(_ADMIN, group, revoke) == "applied"

    assert set((await reader.read_group_grant_snapshot(group.group_id, "skill")).assignments.grants) == {
        _skill_assignment(other_skill),
        _skill_assignment(same_name),
    }
    assert (await reader.read_group_grant_snapshot(other_group.group_id, "skill")).assignments.grants == (
        assignment,
    )


async def test_unknown_group_takes_precedence_over_unknown_skill(
    database: Database,
) -> None:
    writer = _operations(DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY))
    target = SkillRef(source_id=uuid4(), name="triage")
    group = _unregistered_group()

    assert (
        await writer.apply(_ADMIN, group, _patch("grant", target))
        is AdministratorGrantWriteFailure.GROUP_NOT_FOUND
    )
    assert (
        await writer.apply(_ADMIN, group, _patch("revoke", target))
        is AdministratorGrantWriteFailure.GROUP_NOT_FOUND
    )
    assert await create_group_management(database).list_groups() == ()


async def test_exact_grants_block_deletion_and_stale_group_instances_cannot_mutate_replacements(
    database: Database, published_source: ConfiguredSkillSource
) -> None:
    group = await register_skill_group(database, "team")
    target = SkillRef(source_id=published_source.id, name="triage")
    skills = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    writer = _operations(skills)
    assert await writer.apply(_ADMIN, group, _patch("grant", target)) == "applied"
    assert await delete_group(database, group.group_id) == GroupInUse()
    assert await writer.apply(_ADMIN, group, _patch("revoke", target)) == "applied"
    assert await delete_group(database, group.group_id) == GroupDeleted()
    replacement = await register_skill_group(database, group.group_id)
    assert replacement.instance_id != group.instance_id
    assert await skills.grant(replacement, target) is True

    assert (
        await writer.apply(_ADMIN, group, _patch("grant", target))
        is AdministratorGrantWriteFailure.GROUP_NOT_FOUND
    )
    assert (
        await writer.apply(_ADMIN, group, _patch("revoke", target))
        is AdministratorGrantWriteFailure.GROUP_NOT_FOUND
    )
    assert await skills.list_for_group(replacement) == (target,)


async def test_grant_requires_the_exact_published_skill_but_revoke_does_not(
    database: Database, published_source: ConfiguredSkillSource
) -> None:
    group = await register_skill_group(database, "team")
    skills = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    writer = _operations(skills)
    unknown_name = SkillRef(source_id=published_source.id, name="tri")
    unknown_source = SkillRef(source_id=uuid4(), name="triage")

    assert (
        await writer.apply(_ADMIN, group, _patch("grant", unknown_name))
        is AdministratorGrantWriteFailure.SKILL_NOT_PUBLISHED
    )
    assert await writer.apply(_ADMIN, group, _patch("revoke", unknown_source)) == "applied"
    assert await skills.list_for_group(group) == ()


async def test_stale_publication_rejects_new_grants_but_existing_grant_can_be_repeated_and_revoked(
    database: Database, published_source: ConfiguredSkillSource
) -> None:
    group = await register_skill_group(database, "team")
    skills = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    writer = _operations(skills)
    triage = SkillRef(source_id=published_source.id, name="triage")
    review = SkillRef(source_id=published_source.id, name="review")
    assert await skills.grant(group, triage) is True
    updated = await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).replace(
        published_source.id,
        published_source.configuration_version,
        published_source.source.model_copy(update={"name": "New label"}),
    )
    assert isinstance(updated, ConfiguredSkillSource)

    assert await writer.apply(_ADMIN, group, _patch("grant", triage)) == "applied"
    assert (
        await writer.apply(_ADMIN, group, _patch("grant", review))
        is AdministratorGrantWriteFailure.PUBLICATION_NOT_CURRENT
    )
    assert await skills.list_for_group(group) == (triage,)
    assert await writer.apply(_ADMIN, group, _patch("revoke", triage)) == "applied"
    assert await skills.list_for_group(group) == ()


@pytest.mark.parametrize("mutation", ["grant", "revoke"])
async def test_non_administrator_cannot_call_the_grant_writer(
    mutation: Mutation,
) -> None:
    writer = AsyncMock(spec=SkillGrantService)
    changes = _operations(writer)
    denied = AdministratorPrincipal(memberships=("Ops",))
    patch = _patch(mutation, SkillRef(source_id=uuid4(), name="triage"))

    with pytest.raises(AdministratorAccessDenied):
        await changes.apply(denied, _unregistered_group(), patch)

    assert writer.mock_calls == []


@pytest.mark.parametrize("mutation", ["grant", "revoke"])
@pytest.mark.parametrize(
    ("resource", "action"),
    [
        ({"kind": "connector", "connector_id": "catalogue"}, "access"),
        (
            {
                "kind": "connector_capability",
                "connector_id": "catalogue",
                "capability_kind": "tool",
                "capability_key": "list",
            },
            "use",
        ),
        (
            {
                "kind": "filesystem_node",
                "node_id": UUID(int=1),
                "issuer": "https://id.example",
                "scope": "node_only",
            },
            "read",
        ),
        (
            {
                "kind": "filesystem_namespace",
                "namespace_id": UUID(int=1),
                "root_node_id": UUID(int=2),
                "issuer": "https://id.example",
                "scope": "recursive",
            },
            "read",
        ),
    ],
)
async def test_unsupported_assignment_does_not_call_the_skill_service(
    mutation: Mutation, resource: dict[str, str | UUID], action: str
) -> None:
    skills = AsyncMock(spec=SkillGrantService)
    changes = _operations(skills)
    assignment = TypeAdapter(ExplicitGroupGrantAssignment).validate_python(
        {"resource": resource, "action": action}
    )

    patch = SkillGrantPatch.model_construct(
        operation=mutation, resource=assignment.resource, action=action
    )
    assert (
        await changes.apply(_ADMIN, _unregistered_group(), patch)
        is AdministratorGrantWriteFailure.UNSUPPORTED_RESOURCE_KIND
    )
    assert skills.mock_calls == []


@pytest.mark.parametrize("mutation", ["grant", "revoke"])
@pytest.mark.parametrize("field", ["action", "operation"])
async def test_prebuilt_skill_patch_with_invalid_command_is_rejected_before_dispatch(
    mutation: Mutation, field: str,
) -> None:
    skills = AsyncMock(spec=SkillGrantService)
    writer = _operations(skills)
    patch = _patch(mutation, SkillRef(source_id=uuid4(), name="triage"))
    invalid = patch.model_copy(update={field: "access"})

    with pytest.raises(ValidationError):
        await writer.apply(_ADMIN, _unregistered_group(), invalid)

    assert skills.mock_calls == []


@pytest.mark.parametrize("mutation", ["grant", "revoke"])
async def test_failed_grant_transaction_leaves_stored_grants_unchanged(
    database: Database,
    published_source: ConfiguredSkillSource,
    monkeypatch: pytest.MonkeyPatch,
    mutation: Mutation,
) -> None:
    group = await register_skill_group(database, "team")
    skills = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    writer = _operations(skills)
    reader = DatabaseAdministratorGrantReader(database, registry=DEFAULT_TARGET_REGISTRY)
    ref = SkillRef(source_id=published_source.id, name="triage")
    if mutation == "revoke":
        assert await skills.grant(group, ref) is True
    previous = await reader.read_group_grant_snapshot(group.group_id, "skill")
    session = database.session

    @asynccontextmanager
    async def failing_session(
        *, mode: TransactionMode
    ) -> AsyncIterator[DatabaseSession]:
        async with session(mode=mode) as transaction:
            yield transaction
            raise PersistenceOperationError("transaction did not finish")

    with monkeypatch.context() as failing:
        failing.setattr(database, "session", failing_session)
        assert (
            await writer.apply(_ADMIN, group, _patch(mutation, ref))
            is AdministratorGrantWriteFailure.STORAGE_UNAVAILABLE
        )

    assert await reader.read_group_grant_snapshot(group.group_id, "skill") == previous
