from typing import Literal

from pydantic import TypeAdapter

from umbod.core.tool_exposure import ProviderKey

from umbod.core.connectors.sdk.managed.ports import (
    ManagedCatalogUnavailable,
    ManagedConnectorNotFound,
)
from umbod.core.groups import GroupInstance
from umbod.core.permissions.domain import (
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionPatchResult,
    PermissionChangeResult,
    UpdateGroupPermissionsRequest,
    contains_managed_connector_grant,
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

    async def update_group_permissions(
        self, request: UpdateGroupPermissionsRequest
    ) -> PermissionChangeResult:
        patch = ConnectorPermissionPatch(request.connectors, request.capabilities)
        targets = await self._store.grant_targets(patch)
        eligibility = await _validate_patch(self._catalog, patch)
        if eligibility != "eligible":
            return PermissionChangeResult(
                status="rejected", group_id=request.group_id,
                message=_UNKNOWN_TARGET_MESSAGES[eligibility],
            )
        try:
            written = await self._store.write_validated_group_permissions(request, targets)
        except ManagedConnectorNotFound:
            written = False
        if not written:
            return PermissionChangeResult(status="rejected", group_id=request.group_id, message="Unknown connector")
        return self._applied(request.group_id)

    def _applied(self, group_id: str) -> PermissionChangeResult:
        return PermissionChangeResult(
            status="applied",
            group_id=group_id,
            clients_notified=self._notifier.permissions_changed(),
        )


_UNKNOWN_TARGET_MESSAGES = {
    ConnectorPermissionPatchFailure.UNSUPPORTED_RESOURCE_KIND: "Grant individual capabilities on managed connectors",
    ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND: "Unknown connector",
    ConnectorPermissionPatchFailure.CONNECTOR_CAPABILITY_NOT_FOUND: "Unknown connector capability",
}


async def _validate_patch(
    catalog: ConnectorCapabilityPermissionCatalog, patch: ConnectorPermissionPatch
) -> Literal[
    "eligible",
    ConnectorPermissionPatchFailure.UNSUPPORTED_RESOURCE_KIND,
    ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND,
    ConnectorPermissionPatchFailure.CONNECTOR_CAPABILITY_NOT_FOUND,
]:
    if contains_managed_connector_grant(patch.connectors):
        return ConnectorPermissionPatchFailure.UNSUPPORTED_RESOURCE_KIND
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


_PROVIDER_KEY = TypeAdapter(ProviderKey)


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

    async def _validate_exposures(
        self, patch: ConnectorPermissionPatch,
    ) -> Literal["eligible"] | ConnectorPermissionPatchFailure:
        seen: set[str] = set()
        for update in patch.exposures:
            if update.connector_id in seen:
                return ConnectorPermissionPatchFailure.DUPLICATE_TARGET
            seen.add(update.connector_id)
            if update.connector_id.startswith("internal:") or not _PROVIDER_KEY.validator.isinstance_python(
                update.provider_key
            ):
                return ConnectorPermissionPatchFailure.INVALID_PROVIDER_KEY
            if not await self._catalog.has_connector(update.connector_id):
                return ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
        return "eligible"

    async def patch_existing_group(
        self, group: GroupInstance, patch: ConnectorPermissionPatch
    ) -> ConnectorPermissionPatchResult:
        try:
            targets = await self._store.grant_targets(patch)
            eligibility = await _validate_patch(self._catalog, patch)
            if eligibility != "eligible":
                return eligibility
            exposure = await self._validate_exposures(patch)
            if exposure != "eligible":
                return exposure
            write = await self._store.write_existing_group_permissions(group, patch, targets)
        except ManagedConnectorNotFound:
            return ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
        except (
            ManagedCatalogUnavailable,
            PersistenceBusyError,
            PersistenceDecodingError,
            PersistenceOperationError,
        ):
            return ConnectorPermissionPatchFailure.STORAGE_UNAVAILABLE
        if isinstance(write, ConnectorPermissionPatchFailure):
            return write
        if write == "changed":
            self._notifier.permissions_changed()
        return "applied"
