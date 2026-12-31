from typing import Literal, get_args

from pydantic import TypeAdapter

from umbod.core.capabilities.domain import CapabilityKind

from umbod.core.tool_exposure import ProviderKey
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.permissions.authority import ConnectorGrantSnapshot, read_connector_grants_in_session
from umbod.core.permissions.stores.eligibility import (
    grant_targets_in_session, validate_current_patch,
)
from umbod.core.permissions.stores.capability_grants import apply_capability_updates
from umbod.core.permissions.stores.schema import CapabilityRecipient

from umbod.core.connectors.sdk.managed.ports import (
    ManagedCatalogUnavailable,
    ManagedConnectorNotFound,
)
from umbod.core.groups import GroupInstance
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    _capability_sort_key,
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionPatchResult,
    contains_managed_connector_grant,
)
from umbod.core.permissions.ports import (
    AssignablePermissionCatalog,
    ConnectorCapabilityPermissionCatalog,
    ExistingGroupPermissionPatchStore,
    PermissionChangeNotifier,
)
from umbod.core.persistence import (
    Database,
    TransactionMode,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)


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


class InvalidGrant(ValueError):
    pass


class GrantRevisionConflict(Exception):
    pass


def _replacement_patch(
    current: ConnectorGrantSnapshot,
    expected_revision: int,
    direct: tuple[ConnectorCapabilityRef, ...],
) -> ConnectorPermissionPatch:
    if current.revision != expected_revision:
        raise GrantRevisionConflict()
    requested = set(direct)
    if len(requested) != len(direct):
        raise InvalidGrant("Duplicate capability")
    previous = set(current.direct)
    return ConnectorPermissionPatch(
        connectors=(),
        capabilities=tuple(
            CapabilityPermissionUpdate(ref, "enabled" if ref in requested else "disabled")
            for ref in sorted(requested ^ previous, key=_capability_sort_key)
        ),
    )


async def _validate_managed_patch(
    catalog: AssignablePermissionCatalog, patch: ConnectorPermissionPatch,
) -> None:
    additions = {item.capability for item in patch.capabilities if item.permission_status == "enabled"}
    if not additions:
        return
    if any(ref.capability_kind not in get_args(CapabilityKind) for ref in additions):
        raise InvalidGrant("Unknown capability kind")
    if any(
        not value.strip() or "*" in value
        for ref in additions for value in (ref.connector_id, ref.capability_key)
    ):
        raise InvalidGrant("Expected an exact capability")
    if await _validate_patch(catalog, patch) != "eligible":
        raise InvalidGrant("Unknown capability")
    targets = await catalog.list_assignable_targets()
    connectors = {item.connector_id for item in targets.connectors}
    assignable = {
        ConnectorCapabilityRef(item.connector_id, item.capability_kind, item.capability_key)
        for item in targets.capabilities if item.connector_id in connectors
    }
    if additions - assignable:
        raise InvalidGrant("Capability is not assignable")


class ConnectorGrantManagementService:
    def __init__(
        self, database: Database, access: AdministratorAccess, catalog: AssignablePermissionCatalog,
        *, registry: GrantTargetRegistry,
    ) -> None:
        self._database = database
        self._registry = registry
        self._access = access
        self._catalog = catalog

    async def read(
        self, principal: AdministratorPrincipal, target: GrantTarget,
    ) -> ConnectorGrantSnapshot:
        self._access.require(principal)
        async with self._database.read_session() as session:
            return await read_connector_grants_in_session(session, target, registry=self._registry)

    async def replace(
        self, principal: AdministratorPrincipal, target: GrantTarget,
        expected_revision: int, direct: tuple[ConnectorCapabilityRef, ...],
    ) -> ConnectorGrantSnapshot:
        self._access.require(principal)
        self._registry.require_recipient(target, "connectors")
        async with self._database.read_session() as session:
            previous = await read_connector_grants_in_session(session, target, registry=self._registry)
            patch = _replacement_patch(previous, expected_revision, direct)
            targets = await grant_targets_in_session(session, patch)
        try:
            await _validate_managed_patch(self._catalog, patch)
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as write:
                current = await read_connector_grants_in_session(write, target, registry=self._registry)
                if current.revision != expected_revision or current.direct != previous.direct:
                    raise GrantRevisionConflict()
                eligibility = await validate_current_patch(write, patch, targets, managed=True)
                if eligibility == ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND:
                    raise InvalidGrant("Capability inventory changed")
                if isinstance(eligibility, ConnectorPermissionPatchFailure):
                    raise InvalidGrant("Capability is not assignable")
                recipient = CapabilityRecipient(target_kind=target.kind, target_id=target.target_id)
                await apply_capability_updates(write, recipient, patch.capabilities, advance_on_noop=True)
                return await read_connector_grants_in_session(write, target, registry=self._registry)
        except ManagedConnectorNotFound:
            raise InvalidGrant("Unknown managed capability") from None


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
