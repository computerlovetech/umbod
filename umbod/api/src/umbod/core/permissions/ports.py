from typing import Literal, Protocol

from umbod.core.groups import GroupInstance
from umbod.core.persistence import DatabaseSession
from umbod.core.permissions.domain import (
    AssignablePermissionTargets,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionPatchResult,
    GrantTargetSnapshot,
    GroupPermissionSet,
    GroupPermissionSummary,
    UpdateGroupPermissionsRequest,
)


class GroupPermissionLookup(Protocol):
    async def list_group_permissions(self, group_id: str) -> GroupPermissionSet: ...


class GroupInstancePermissionReader(Protocol):
    async def read_for_group_instance(self, group: GroupInstance) -> GroupPermissionSet: ...


class ExistingGroupPermissionPatcher(Protocol):
    async def patch_existing_group(
        self, group: GroupInstance, patch: ConnectorPermissionPatch
    ) -> ConnectorPermissionPatchResult: ...


type ConnectorPermissionPatchWriteResult = Literal["changed", "unchanged"] | ConnectorPermissionPatchFailure


class GrantTargetReader(Protocol):
    async def grant_targets(self, patch: ConnectorPermissionPatch) -> GrantTargetSnapshot: ...


class ExistingGroupPermissionPatchStore(GrantTargetReader, Protocol):
    async def write_existing_group_permissions(
        self, group: GroupInstance, patch: ConnectorPermissionPatch, targets: GrantTargetSnapshot,
    ) -> ConnectorPermissionPatchWriteResult: ...


class GroupPermissionReader(GroupPermissionLookup, Protocol):
    async def list_group_identifiers(self) -> tuple[GroupPermissionSummary, ...]: ...

    async def list_all_group_permissions(self) -> tuple[GroupPermissionSet, ...]: ...


class GroupPermissionStore(GroupPermissionReader, GrantTargetReader, Protocol):
    async def write_existing_group_in_session(
        self, session: DatabaseSession, group: GroupInstance, patch: ConnectorPermissionPatch, targets: GrantTargetSnapshot,
    ) -> ConnectorPermissionPatchWriteResult: ...

    async def write_validated_group_permissions(
        self, request: UpdateGroupPermissionsRequest, targets: GrantTargetSnapshot,
    ) -> bool: ...

    async def update_group_permissions(self, request: UpdateGroupPermissionsRequest) -> None: ...


class ConnectorCapabilityPermissionCatalog(Protocol):
    async def has_connector(self, connector_id: str) -> bool: ...

    async def has_capability(self, capability: ConnectorCapabilityRef) -> bool: ...


class AssignablePermissionCatalog(ConnectorCapabilityPermissionCatalog, Protocol):
    async def list_assignable_targets(self) -> AssignablePermissionTargets: ...


class PermissionChangeNotifier(Protocol):
    def permissions_changed(self) -> bool: ...
