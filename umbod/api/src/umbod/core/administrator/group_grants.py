from typing import assert_never

from pydantic import TypeAdapter

from umbod.core.filesystem.group_grants import (
    FilesystemNamespaceGroupGrant,
    FilesystemNodeGroupGrant,
)
from umbod.core.filesystem.stores.group_grants import (
    bound_filesystem_namespace_grant_reader,
    bound_filesystem_node_grant_reader,
)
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

from .grant_assignments import (
    ExplicitGroupGrantAssignment,
    GroupGrantAssignments,
    GrantSelection,
)
from .ports import AdministratorGrantReader


_ASSIGNMENT = TypeAdapter(ExplicitGroupGrantAssignment)


class DatabaseAdministratorGrantReader(AdministratorGrantReader):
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
        async with self._database.read_session() as session:
            group_read = await bind_registered_group_read(session, group_id)
            grants = (
                await _assignments(group_read, selection)
                if group_read is not None
                else ()
            )
        return GroupGrantAssignments(
            group_id=group_id, resource_kind=selection, grants=grants
        )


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
