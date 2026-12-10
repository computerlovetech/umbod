from collections.abc import Awaitable, Callable
from typing import Literal, assert_never

from pydantic import TypeAdapter

from umbod.core.filesystem.group_grants import (
    FilesystemNamespaceGroupGrant,
    FilesystemNodeGroupGrant,
)
from umbod.core.filesystem.stores.group_grants import (
    bound_filesystem_namespace_grant_reader,
    bound_filesystem_node_grant_reader,
)
from umbod.core.groups.models import GroupInstance, GroupNotFound
from umbod.core.groups.stores.reads import (
    RegisteredGroupRead,
    bind_registered_group_read,
)
from umbod.core.permissions.domain import GroupPermissionSet
from umbod.core.permissions.grants import (
    ConnectorGroupGrant,
    permission_set_from_grants,
)
from umbod.core.permissions.stores.grant_reader import connector_grant_reader
from umbod.core.persistence import Database
from umbod.core.skills.grant_reader import SkillGroupGrant, skill_grant_reader
from umbod.core.skills.grants import SkillGrantFailure, SkillGrantService, SkillRef

from .grant_assignments import (
    AdministratorGrantWriteFailure,
    AdministratorGrantWriteResult,
    ExplicitGroupGrantAssignment,
    GroupGrantAssignments,
    GroupGrantSnapshot,
    GrantSelection,
)
from .ports import (
    AdministratorGrantReader,
    AdministratorGrantSnapshotReader,
    AdministratorGrantWriter,
)


_ASSIGNMENT = TypeAdapter(ExplicitGroupGrantAssignment)


class DatabaseAdministratorGrantReader(
    AdministratorGrantReader, AdministratorGrantSnapshotReader
):
    def __init__(self, database: Database) -> None:
        self._database = database

    async def list_group_permissions(self, group_id: str) -> GroupPermissionSet:
        async with self._database.read_session() as session:
            group_read = await bind_registered_group_read(session, group_id)
            grants = (
                await _connector_grants(group_read) if group_read is not None else ()
            )
        return permission_set_from_grants(group_id, grants)

    async def list_group_grants(
        self, group_id: str, selection: GrantSelection
    ) -> GroupGrantAssignments:
        return (await self.read_group_grant_snapshot(group_id, selection)).assignments

    async def read_group_grant_snapshot(
        self, group_id: str, selection: GrantSelection
    ) -> GroupGrantSnapshot:
        async with self._database.read_session() as session:
            group_read = await bind_registered_group_read(session, group_id)
            if group_read is None:
                return GroupGrantSnapshot(
                    group=GroupNotFound(),
                    assignments=GroupGrantAssignments(
                        group_id=group_id, resource_kind=selection, grants=()
                    ),
                )
            return GroupGrantSnapshot(
                group=group_read.group,
                assignments=GroupGrantAssignments(
                    group_id=group_id,
                    resource_kind=selection,
                    grants=await _assignments(group_read, selection),
                ),
            )


class ResourceAdministratorGrantWriter(AdministratorGrantWriter):
    def __init__(self, skills: SkillGrantService) -> None:
        self._skills = skills

    async def grant(
        self, group: GroupInstance, assignment: ExplicitGroupGrantAssignment
    ) -> AdministratorGrantWriteResult:
        return await _write_assignment(group, assignment, self._skills.grant)

    async def revoke(
        self, group: GroupInstance, assignment: ExplicitGroupGrantAssignment
    ) -> AdministratorGrantWriteResult:
        return await _write_assignment(group, assignment, self._skills.revoke)


type SkillGrantMutation = Callable[
    [GroupInstance, SkillRef], Awaitable[Literal[True] | SkillGrantFailure]
]


async def _write_assignment(
    group: GroupInstance,
    assignment: ExplicitGroupGrantAssignment,
    mutate_skill: SkillGrantMutation,
) -> AdministratorGrantWriteResult:
    validated = _ASSIGNMENT.validate_python(
        {"resource": assignment.resource, "action": assignment.action}
    )
    resource = validated.resource
    if resource.kind != "skill":
        return AdministratorGrantWriteFailure.UNSUPPORTED_RESOURCE_KIND
    skill = SkillRef(source_id=resource.source_id, name=resource.name)
    return _skill_write_result(await mutate_skill(group, skill))


def _skill_write_result(
    result: Literal[True] | SkillGrantFailure,
) -> AdministratorGrantWriteResult:
    match result:
        case True:
            return "applied"
        case SkillGrantFailure.GROUP_NOT_FOUND:
            return AdministratorGrantWriteFailure.GROUP_NOT_FOUND
        case SkillGrantFailure.SKILL_NOT_PUBLISHED:
            return AdministratorGrantWriteFailure.SKILL_NOT_PUBLISHED
        case SkillGrantFailure.PUBLICATION_NOT_CURRENT:
            return AdministratorGrantWriteFailure.PUBLICATION_NOT_CURRENT
        case SkillGrantFailure.STORAGE_UNAVAILABLE:
            return AdministratorGrantWriteFailure.STORAGE_UNAVAILABLE
    assert_never(result)


async def _connector_grants(
    group_read: RegisteredGroupRead,
) -> tuple[ConnectorGroupGrant, ...]:
    return await connector_grant_reader(group_read).list_for_group(
        group_read.group.instance_id
    )


type StoredGrant = (
    ConnectorGroupGrant
    | SkillGroupGrant
    | FilesystemNodeGroupGrant
    | FilesystemNamespaceGroupGrant
)


async def _selected_grants(
    group_read: RegisteredGroupRead,
    selection: GrantSelection,
) -> tuple[StoredGrant, ...]:
    instance_id = group_read.group.instance_id
    match selection:
        case "skill":
            return await skill_grant_reader(group_read).list_for_group(instance_id)
        case "filesystem_node":
            return await bound_filesystem_node_grant_reader(group_read).list_for_group(
                instance_id
            )
        case "filesystem_namespace":
            return await bound_filesystem_namespace_grant_reader(
                group_read
            ).list_for_group(instance_id)
        case "connector" | "connector_capability":
            grants = await _connector_grants(group_read)
            return tuple(grant for grant in grants if grant.resource.kind == selection)
        case "all":
            return (
                *await _connector_grants(group_read),
                *await _selected_grants(group_read, "skill"),
                *await _selected_grants(group_read, "filesystem_node"),
                *await _selected_grants(group_read, "filesystem_namespace"),
            )
    assert_never(selection)


async def _assignments(
    group_read: RegisteredGroupRead,
    selection: GrantSelection,
) -> tuple[ExplicitGroupGrantAssignment, ...]:
    grants = await _selected_grants(group_read, selection)
    return tuple(
        _ASSIGNMENT.validate_python(
            {"resource": grant.resource, "action": grant.action}
        )
        for grant in grants
    )
