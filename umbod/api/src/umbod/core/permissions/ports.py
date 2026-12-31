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
)


class GroupPermissionLookup(Protocol):
    async def list_group_permissions(self, group_id: str) -> GroupPermissionSet: ...


class ExistingGroupPermissionPatcher(Protocol):
    async def patch_existing_group(
        self, group: GroupInstance, patch: ConnectorPermissionPatch
    ) -> ConnectorPermissionPatchResult: ...


type ConnectorPermissionPatchWriteResult = Literal["changed", "unchanged"] | ConnectorPermissionPatchFailure


class ExistingGroupPermissionPatchStore(Protocol):
    async def grant_targets(self, patch: ConnectorPermissionPatch) -> GrantTargetSnapshot: ...

    async def write_existing_group_permissions(
        self, group: GroupInstance, patch: ConnectorPermissionPatch, targets: GrantTargetSnapshot,
    ) -> ConnectorPermissionPatchWriteResult: ...


class GroupPermissionReader(Protocol):
    async def list_all_group_permissions(self) -> tuple[GroupPermissionSet, ...]: ...


class GroupPermissionStore(GroupPermissionLookup, GroupPermissionReader, ExistingGroupPermissionPatchStore, Protocol):
    async def write_existing_group_in_session(
        self, session: DatabaseSession, group: GroupInstance, patch: ConnectorPermissionPatch, targets: GrantTargetSnapshot,
    ) -> ConnectorPermissionPatchWriteResult: ...


class ConnectorCapabilityPermissionCatalog(Protocol):
    async def has_connector(self, connector_id: str) -> bool: ...

    async def has_capability(self, capability: ConnectorCapabilityRef) -> bool: ...


class AssignablePermissionCatalog(ConnectorCapabilityPermissionCatalog, Protocol):
    async def list_assignable_targets(self) -> AssignablePermissionTargets: ...


class PermissionChangeNotifier(Protocol):
    def permissions_changed(self) -> bool: ...
