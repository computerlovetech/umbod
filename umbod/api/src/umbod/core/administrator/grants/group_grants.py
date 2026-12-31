from typing import Literal

from pydantic import TypeAdapter

from umbod.core.filesystem.group_grants import FilesystemNamespaceGroupGrant, FilesystemNodeGroupGrant
from umbod.core.filesystem.stores.group_grants import (
    bound_filesystem_namespace_grant_reader,
    bound_filesystem_node_grant_reader,
)
from umbod.core.group_grants import GroupGrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.groups.models import GroupNotFound
from umbod.core.groups.stores.reads import (
    RegisteredGroupRead,
    bind_registered_group_read,
)
from umbod.core.permissions.domain import GroupPermissionSet
from umbod.core.permissions.grants import (
    CapabilityKey,
    ConnectorCapabilityResource,
    ConnectorId,
    ConnectorResource,
)
from umbod.core.permissions.stores.grant_reader import read_group_permissions
from umbod.core.persistence import Database
from umbod.core.skills.grant_reader import SkillGrant, read_skill_grants

from .assignments import (
    ExplicitGroupGrantAssignment,
    GroupGrantAssignment,
    GroupGrantAssignments,
    GroupGrantSnapshot,
    GrantSelection,
)
from .ports import AdministratorGrantSnapshotReader


_ASSIGNMENT = TypeAdapter(ExplicitGroupGrantAssignment)


class DatabaseAdministratorGrantReader(AdministratorGrantSnapshotReader):
    def __init__(self, database: Database, *, registry: GrantTargetRegistry) -> None:
        self._database = database
        self._registry = registry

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
                    grants=await _assignments(group_read, selection, registry=self._registry),
                ),
            )


def _connector_assignments(
    permissions: GroupPermissionSet, selection: GrantSelection
) -> tuple[ExplicitGroupGrantAssignment, ...]:
    assignments: list[ExplicitGroupGrantAssignment] = []
    if selection in ("all", "connector"):
        assignments.extend(
            GroupGrantAssignment[ConnectorResource, Literal["access"]](
                resource=ConnectorResource(kind="connector", connector_id=ConnectorId(identifier)),
                action="access",
            )
            for identifier in permissions.connector_ids
        )
    if selection in ("all", "connector_capability"):
        assignments.extend(
            GroupGrantAssignment[ConnectorCapabilityResource, Literal["use"]](
                resource=ConnectorCapabilityResource(
                    kind="connector_capability",
                    connector_id=ConnectorId(ref.connector_id),
                    capability_kind=ref.capability_kind,
                    capability_key=CapabilityKey(ref.capability_key),
                ),
                action="use",
            )
            for ref in permissions.capabilities
        )
    return tuple(assignments)


async def _assignments(
    group_read: RegisteredGroupRead, selection: GrantSelection, *, registry: GrantTargetRegistry
) -> tuple[ExplicitGroupGrantAssignment, ...]:
    assignments: list[ExplicitGroupGrantAssignment] = []
    if selection in ("all", "connector", "connector_capability"):
        permissions = await read_group_permissions(group_read.session, group_read.group.group_id)
        assignments.extend(_connector_assignments(permissions, selection))

    target = GroupGrantTarget(kind="group", instance_id=group_read.group.instance_id)
    grants: list[SkillGrant | FilesystemNodeGroupGrant | FilesystemNamespaceGroupGrant] = []
    if selection in ("all", "skill"):
        grants.extend(await read_skill_grants(group_read.session, target, registry=registry))
    if selection in ("all", "filesystem_node"):
        grants.extend(await bound_filesystem_node_grant_reader(group_read).list_for_target(target))
    if selection in ("all", "filesystem_namespace"):
        grants.extend(await bound_filesystem_namespace_grant_reader(group_read).list_for_target(target))
    assignments.extend(
        _ASSIGNMENT.validate_python({"resource": grant.resource, "action": grant.action})
        for grant in grants
    )
    return tuple(assignments)
