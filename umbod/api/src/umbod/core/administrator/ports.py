from typing import Protocol

from umbod.core.groups.models import Group, GroupInstance
from umbod.core.identity_directory.models import DirectoryScope, UserPage
from umbod.core.permissions.domain import (
    AssignablePermissionTargets,
    PermissionChangeResult,
    UpdateGroupPermissionsRequest,
)
from umbod.core.permissions.ports import GroupPermissionLookup

from .grant_assignments import (
    AdministratorGrantWriteResult,
    ExplicitGroupGrantAssignment,
    GroupGrantAssignments,
    GroupGrantSnapshot,
    GrantSelection,
)
from .models import ConnectorInventoryEntry


class ConnectorInventory(Protocol):
    async def list_connectors(self) -> tuple[ConnectorInventoryEntry, ...]: ...


class RegisteredGroupReader(Protocol):
    async def list_groups(self) -> tuple[Group, ...]: ...


class AssignableTargetReader(Protocol):
    async def list_assignable_targets(self) -> AssignablePermissionTargets: ...


class ObservedUserSearch(Protocol):
    async def search_users(self, scope: DirectoryScope) -> UserPage: ...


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
