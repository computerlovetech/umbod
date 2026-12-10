from typing import Literal

from umbod.core.connectors.portable.managed.ports import (
    ManagedCatalogUnavailable,
    ManagedConnectorNotFound,
)
from umbod.core.groups import GroupInstance
from umbod.core.permissions.domain import (
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionPatchResult,
    GroupPermissionSet,
    GroupPermissionSummary,
    PermissionChangeResult,
    UpdateGroupPermissionsRequest,
)
from umbod.core.permissions.ports import (
    ConnectorCapabilityPermissionCatalog,
    ExistingGroupPermissionPatchStore,
    GroupPermissionStore,
    PermissionChangeNotifier,
)
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)


class GroupPermissionManagementService:
    def __init__(
        self,
        store: GroupPermissionStore,
        catalog: ConnectorCapabilityPermissionCatalog,
        notifier: PermissionChangeNotifier,
    ) -> None:
        self._store = store
        self._catalog = catalog
        self._notifier = notifier

    async def list_group_identifiers(self) -> tuple[GroupPermissionSummary, ...]:
        return await self._store.list_group_identifiers()

    async def list_group_permissions(self, group_id: str) -> GroupPermissionSet:
        return await self._store.list_group_permissions(group_id)

    async def register_permission_group(self, group_id: str) -> PermissionChangeResult:
        if not group_id.strip():
            return PermissionChangeResult(
                status="rejected", group_id=group_id, message="Group ID must not be empty"
            )
        await self._store.register_group(group_id)
        return self._applied(group_id)

    async def update_group_permissions(
        self, request: UpdateGroupPermissionsRequest
    ) -> PermissionChangeResult:
        eligibility = await _validate_patch(
            self._catalog, ConnectorPermissionPatch(request.connectors, request.capabilities)
        )
        if eligibility != "eligible":
            return PermissionChangeResult(
                status="rejected", group_id=request.group_id,
                message=_UNKNOWN_TARGET_MESSAGES[eligibility],
            )
        try:
            await self._store.update_group_permissions(request)
        except ManagedConnectorNotFound:
            return PermissionChangeResult(status="rejected", group_id=request.group_id, message="Unknown connector")
        return self._applied(request.group_id)

    def _applied(self, group_id: str) -> PermissionChangeResult:
        return PermissionChangeResult(
            status="applied",
            group_id=group_id,
            clients_notified=self._notifier.permissions_changed(),
        )


_UNKNOWN_TARGET_MESSAGES = {
    ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND: "Unknown connector",
    ConnectorPermissionPatchFailure.CONNECTOR_CAPABILITY_NOT_FOUND: "Unknown connector capability",
}


async def _validate_patch(
    catalog: ConnectorCapabilityPermissionCatalog, patch: ConnectorPermissionPatch
) -> Literal[
    "eligible",
    ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND,
    ConnectorPermissionPatchFailure.CONNECTOR_CAPABILITY_NOT_FOUND,
]:
    for connector in patch.connectors:
        if connector.permission_status == "enabled" and not await catalog.has_connector(
            connector.connector_id
        ):
            return ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
    for capability in patch.capabilities:
        if capability.permission_status == "enabled" and not await catalog.has_capability(
            capability.capability
        ):
            return ConnectorPermissionPatchFailure.CONNECTOR_CAPABILITY_NOT_FOUND
    return "eligible"


class ExistingGroupPermissionPatchService:
    def __init__(
        self,
        store: ExistingGroupPermissionPatchStore,
        catalog: ConnectorCapabilityPermissionCatalog,
        notifier: PermissionChangeNotifier,
    ) -> None:
        self._store = store
        self._catalog = catalog
        self._notifier = notifier

    async def patch_existing_group(
        self, group: GroupInstance, patch: ConnectorPermissionPatch
    ) -> ConnectorPermissionPatchResult:
        try:
            eligibility = await _validate_patch(self._catalog, patch)
            if eligibility != "eligible":
                return eligibility
            write = await self._store.write_existing_group_permissions(group, patch)
        except ManagedConnectorNotFound:
            return ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
        except (
            ManagedCatalogUnavailable,
            PersistenceBusyError,
            PersistenceDecodingError,
            PersistenceOperationError,
        ):
            return ConnectorPermissionPatchFailure.STORAGE_UNAVAILABLE
        if write == ConnectorPermissionPatchFailure.GROUP_INSTANCE_CHANGED:
            return ConnectorPermissionPatchFailure.GROUP_INSTANCE_CHANGED
        if write == "changed":
            self._notifier.permissions_changed()
        return "applied"


AdminGroupPermissionManagement = GroupPermissionManagementService
