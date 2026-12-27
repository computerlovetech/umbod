from typing import Protocol

from umbod.core.groups.models import GroupInstance
from umbod.core.permissions.domain import PermissionChangeResult, UpdateGroupPermissionsRequest
from umbod.core.permissions.ports import GroupPermissionLookup

from .assignments import (
    AdministratorGrantWriteResult,
    ExplicitGroupGrantAssignment,
    GroupGrantAssignments,
    GroupGrantSnapshot,
    GrantSelection,
)


class AdministratorGrantReader(GroupPermissionLookup, Protocol):
    async def list_group_grants(self, group_id: str, selection: GrantSelection) -> GroupGrantAssignments: ...


class AdministratorGrantSnapshotReader(Protocol):
    async def read_group_grant_snapshot(
        self, group_id: str, selection: GrantSelection
    ) -> GroupGrantSnapshot: ...


class AdministratorGrantWriter(Protocol):
    async def grant(
        self, group: GroupInstance, assignment: ExplicitGroupGrantAssignment
    ) -> AdministratorGrantWriteResult: ...

    async def revoke(
        self, group: GroupInstance, assignment: ExplicitGroupGrantAssignment
    ) -> AdministratorGrantWriteResult: ...


class GroupPermissionPatcher(Protocol):
    async def update_group_permissions(
        self, request: UpdateGroupPermissionsRequest
    ) -> PermissionChangeResult: ...
