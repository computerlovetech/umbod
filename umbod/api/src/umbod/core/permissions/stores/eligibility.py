from umbod.core.connectors.downstream_mcp.stores.discovery_generation import discovery_generations
from umbod.core.connectors.sdk.managed.evidence import InventoryRecord, read_inventory_record
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorNotFound
from umbod.core.permissions.domain import (
    ConnectorCapabilityRef, ConnectorPermissionPatch, ConnectorPermissionPatchFailure, GrantTargetSnapshot,
    supports_connector_grant,
)
from umbod.core.persistence import DatabaseSession, ReadSession
from umbod.core.tool_exposure import ExposureMode

from .provider_inventory import eligible_inventory, pinned_provider


def permitted_exposure(mode: ExposureMode, *, direct_only: bool) -> bool:
    return not direct_only or mode == "direct"


def _target_ids(patch: ConnectorPermissionPatch) -> frozenset[str]:
    return frozenset(
        {item.connector_id for item in patch.connectors if item.permission_status == "enabled"}
        | {item.capability.connector_id for item in patch.capabilities if item.permission_status == "enabled"}
        | {item.connector_id for item in patch.exposures}
    )


async def grant_targets_in_session(session: ReadSession, patch: ConnectorPermissionPatch) -> GrantTargetSnapshot:
    ids = _target_ids(patch)
    revisions: dict[str, str] = {}
    for key in ids:
        if not supports_connector_grant(key):
            record = await read_inventory_record(session, str(managed_id_from_permission_id(key)))
            if isinstance(record, InventoryRecord):
                revisions[key] = record.checksum
    return GrantTargetSnapshot(ids, await discovery_generations(session, ids), revisions)


async def validate_current_patch(
    session: DatabaseSession, patch: ConnectorPermissionPatch, targets: GrantTargetSnapshot,
    *, managed: bool,
) -> frozenset[str] | ConnectorPermissionPatchFailure:
    if await grant_targets_in_session(session, patch) != targets:
        return ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
    direct_only = await managed_restrictions(session, patch)
    if managed:
        if patch.connectors or patch.exposures:
            return ConnectorPermissionPatchFailure.UNSUPPORTED_RESOURCE_KIND
        if not await _shared_additions_available(session, patch):
            return ConnectorPermissionPatchFailure.CONNECTOR_CAPABILITY_NOT_FOUND
    return direct_only


async def managed_restrictions(
    session: ReadSession, patch: ConnectorPermissionPatch,
) -> frozenset[str]:
    direct_only: set[str] = set()
    for key in _target_ids(patch):
        if supports_connector_grant(key):
            continue
        pinned = await pinned_provider(session, key)
        if not pinned:
            raise ManagedConnectorNotFound()
        capabilities = pinned.bundle.inventory.capabilities
        if capabilities.direct_only:
            direct_only.add(key)
        requested = {
            (item.capability.capability_kind, item.capability.capability_key)
            for item in patch.capabilities
            if item.capability.connector_id == key and item.permission_status == "enabled"
        }
        if requested - capabilities.identities:
            raise ManagedConnectorNotFound()
    return frozenset(direct_only)


async def _shared_additions_available(
    session: DatabaseSession, patch: ConnectorPermissionPatch,
) -> bool:
    requested: dict[str, set[ConnectorCapabilityRef]] = {}
    for item in patch.capabilities:
        ref = item.capability
        if item.permission_status == "enabled" and supports_connector_grant(ref.connector_id):
            requested.setdefault(ref.connector_id, set()).add(ref)
    inventory = await eligible_inventory(session, frozenset(requested))
    return all(refs <= inventory[key].capabilities for key, refs in requested.items())
