from typing import Literal, Protocol

from umbod.core.groups import GroupInstance
from umbod.core.permissions.domain import (
    AssignablePermissionTargets,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionPatchResult,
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


type ConnectorPermissionPatchWriteResult = Literal[
    "changed", "unchanged", ConnectorPermissionPatchFailure.GROUP_INSTANCE_CHANGED
]


class ExistingGroupPermissionPatchStore(Protocol):
    async def write_existing_group_permissions(
        self, group: GroupInstance, patch: ConnectorPermissionPatch
    ) -> ConnectorPermissionPatchWriteResult: ...


class GroupPermissionReader(GroupPermissionLookup, Protocol):
    async def list_group_identifiers(self) -> tuple[GroupPermissionSummary, ...]: ...

    async def list_all_group_permissions(self) -> tuple[GroupPermissionSet, ...]: ...


class GroupPermissionRegistry(Protocol):
    async def register_group(self, group_id: str) -> None: ...


class GroupPermissionStore(GroupPermissionReader, GroupPermissionRegistry, Protocol):
    async def update_group_permissions(self, request: UpdateGroupPermissionsRequest) -> None: ...


class ConnectorCapabilityPermissionCatalog(Protocol):
    async def has_connector(self, connector_id: str) -> bool: ...

    async def has_capability(self, capability: ConnectorCapabilityRef) -> bool: ...


class AssignablePermissionCatalog(ConnectorCapabilityPermissionCatalog, Protocol):
    async def list_assignable_targets(self) -> AssignablePermissionTargets: ...


class PermissionChangeNotifier(Protocol):
    def permissions_changed(self) -> bool: ...
