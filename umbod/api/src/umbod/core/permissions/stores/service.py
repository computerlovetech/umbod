from uuid import uuid4

from messaging.events import McpGroupPermissionChanged
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.groups import GroupInstance
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.groups.stores.registration import register_group_in_session
from umbod.core.connectors.downstream_mcp.stores.discovery_generation import discovery_generations
from umbod.core.connectors.sdk.managed.evidence import InventoryRecord, read_inventory_record
from umbod.core.connectors.sdk.managed.pinned_source import (
    find_pinned_manifest, read_managed_connector, require_managed_permission_target,
)
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorNotFound
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionUpdate,
    GrantTargetSnapshot,
    GroupPermissionSet,
    GroupPermissionSummary,
    UpdateGroupPermissionsRequest,
    _capability_sort_key,
    contains_managed_connector_grant,
    supports_connector_grant,
)
from umbod.core.system_settings.provider_exposure import (
    ExposureRejection,
    prepare_exposure,
    read_exposure_state,
    save_exposure_state,
)
from umbod.core.tool_exposure import ExposureState
from umbod.core.permissions.grants import permission_set_from_grants
from umbod.core.permissions.ports import ConnectorPermissionPatchWriteResult
from umbod.core.permissions.stores.grant_reader import resolve_connector_group_grant_reader
from umbod.core.permissions.stores.reads import read_connector_capabilities, read_connector_ids
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID,
    CAPABILITY_PERMISSION_GROUP_ID,
    CAPABILITY_PERMISSION_KEY,
    CAPABILITY_PERMISSION_KIND,
    CONNECTOR_PERMISSION_CONNECTOR_ID,
    CONNECTOR_PERMISSION_GROUP_ID,
    GroupCapabilityPermissionKey,
    GroupCapabilityPermissionRecord,
    GroupConnectorPermissionKey,
    GroupConnectorPermissionRecord,
)
from umbod.core.persistence.ports import Database, DatabaseSession, ReadSession, TransactionMode
from umbod.core.persistence.query import (
    AllOf,
    DeleteQuery,
    Equals,
    InsertCommand,
    Table,
)


def _target_ids(patch: ConnectorPermissionPatch) -> frozenset[str]:
    return frozenset(
        {item.connector_id for item in patch.connectors if item.permission_status == "enabled"}
        | {item.capability.connector_id for item in patch.capabilities if item.permission_status == "enabled"}
        | {item.connector_id for item in patch.exposures}
    )


async def _grant_targets(session: ReadSession, ids: frozenset[str]) -> GrantTargetSnapshot:
    revisions: dict[str, str] = {}
    for key in ids:
        if not supports_connector_grant(key):
            record = await read_inventory_record(session, str(managed_id_from_permission_id(key)))
            if isinstance(record, InventoryRecord):
                revisions[key] = record.checksum
    return GrantTargetSnapshot(ids, await discovery_generations(session, ids), revisions)


async def _managed_restrictions(
    session: ReadSession, patch: ConnectorPermissionPatch,
) -> frozenset[str]:
    direct_only: set[str] = set()
    for key in _target_ids(patch):
        if supports_connector_grant(key):
            continue
        await require_managed_permission_target(session, key)
        managed = await read_managed_connector(session, managed_id_from_permission_id(key))
        manifest = await find_pinned_manifest(session, managed)
        if not isinstance(manifest, tuple):
            raise ManagedConnectorNotFound()
        capabilities = manifest[0].inventory.capabilities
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


class GroupPermissionStoreService:
    def __init__(
        self,
        database: Database,
        connector_permissions: Table[GroupConnectorPermissionRecord, GroupConnectorPermissionKey],
        capability_permissions: Table[
            GroupCapabilityPermissionRecord, GroupCapabilityPermissionKey
        ],
    ) -> None:
        self._database = database
        self._connector_permissions = connector_permissions
        self._capability_permissions = capability_permissions

    async def list_group_permissions(self, group_id: str) -> GroupPermissionSet:
        async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
            return await self.list_group_permissions_in_session(session, group_id)

    async def read_for_group_instance(self, group: GroupInstance) -> GroupPermissionSet:
        async with self._database.read_session() as session:
            reader = await resolve_connector_group_grant_reader(
                session, group, self._connector_permissions, self._capability_permissions
            )
            if reader is None:
                return GroupPermissionSet(group_id="", connector_ids=(), capabilities=())
            grants = await reader.list_for_group(group.instance_id)
            return permission_set_from_grants(group.group_id, grants)

    async def list_group_permissions_in_session(
        self, session: ReadSession, group_id: str
    ) -> GroupPermissionSet:
        return GroupPermissionSet(
            group_id=group_id,
            connector_ids=await read_connector_ids(session, self._connector_permissions, group_id),
            capabilities=await read_connector_capabilities(session, self._capability_permissions, group_id),
        )

    async def list_group_identifiers(self) -> tuple[GroupPermissionSummary, ...]:
        groups = await create_group_management(self._database).list_groups()
        return tuple(GroupPermissionSummary(group_id=group.group_id) for group in groups)

    async def list_all_group_permissions(self) -> tuple[GroupPermissionSet, ...]:
        permission_sets = []
        for summary in await self.list_group_identifiers():
            permission_sets.append(await self.list_group_permissions(summary.group_id))
        return tuple(permission_sets)

    async def grant_targets(self, patch: ConnectorPermissionPatch) -> GrantTargetSnapshot:
        async with self._database.read_session() as session:
            return await _grant_targets(session, _target_ids(patch))

    async def write_validated_group_permissions(
        self, request: UpdateGroupPermissionsRequest, targets: GrantTargetSnapshot,
    ) -> bool:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            patch = ConnectorPermissionPatch(request.connectors, request.capabilities)
            if await _grant_targets(session, _target_ids(patch)) != targets:
                return False
            await self._write(session, request)
            return True

    async def update_group_permissions(self, request: UpdateGroupPermissionsRequest) -> None:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await self._write(session, request)

    async def _write(self, session: DatabaseSession, request: UpdateGroupPermissionsRequest) -> None:
        previous = await self.list_group_permissions_in_session(session, request.group_id)
        await self.update_group_permissions_in_session(session, request)
        current = await self.list_group_permissions_in_session(session, request.group_id)
        await _append_permission_changes(session, previous, current)

    async def update_group_permissions_in_session(
        self,
        session: DatabaseSession,
        request: UpdateGroupPermissionsRequest,
    ) -> None:
        if contains_managed_connector_grant(request.connectors):
            raise ManagedConnectorNotFound()
        patch = ConnectorPermissionPatch(request.connectors, request.capabilities)
        await _managed_restrictions(session, patch)
        await register_group_in_session(session, request.group_id)
        await self._apply_patch(session, request.group_id, patch)

    async def write_existing_group_permissions(
        self, group: GroupInstance, patch: ConnectorPermissionPatch, targets: GrantTargetSnapshot,
    ) -> ConnectorPermissionPatchWriteResult:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await self.write_existing_group_in_session(session, group, patch, targets)

    async def write_existing_group_in_session(
        self, session: DatabaseSession, group: GroupInstance, patch: ConnectorPermissionPatch, targets: GrantTargetSnapshot,
    ) -> ConnectorPermissionPatchWriteResult:
        if contains_managed_connector_grant(patch.connectors):
            return ConnectorPermissionPatchFailure.UNSUPPORTED_RESOURCE_KIND
        if await read_group_instance(session, group.group_id) != group:
            return ConnectorPermissionPatchFailure.GROUP_INSTANCE_CHANGED
        if await _grant_targets(session, _target_ids(patch)) != targets:
            return ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
        direct_only = await _managed_restrictions(session, patch)
        exposures: dict[str, ExposureState] = {}
        for update in patch.exposures:
            if update.connector_id in direct_only and update.mode not in ("inherit", "direct"):
                return ConnectorPermissionPatchFailure.DIRECT_TOOLS_REQUIRED
            current = await read_exposure_state(session, update.provider_key, "direct")
            change = await prepare_exposure(
                session, update.provider_key, update.expected_revision,
                update.apply(group.group_id, current.policy), current.policy.mode,
            )
            if isinstance(change, ExposureRejection):
                return ConnectorPermissionPatchFailure(change.code)
            if change is not None:
                exposures[update.provider_key] = change
        previous = await self.list_group_permissions_in_session(session, group.group_id)
        await self._apply_patch(session, group.group_id, patch)
        current = await self.list_group_permissions_in_session(session, group.group_id)
        for key, state in exposures.items():
            await save_exposure_state(session, key, state)
        if previous == current and not exposures:
            return "unchanged"
        await _append_permission_changes(session, previous, current)
        return "changed"

    async def _apply_patch(
        self, session: DatabaseSession, group_id: str, patch: ConnectorPermissionPatch
    ) -> None:
        for connector in patch.connectors:
            await self._update_connector_permission(session, group_id, connector)
        for capability in patch.capabilities:
            await self._update_capability_permission(session, group_id, capability)

    async def _update_connector_permission(
        self,
        session: DatabaseSession,
        group_id: str,
        update: ConnectorPermissionUpdate,
    ) -> None:
        query = DeleteQuery(
            AllOf(
                (
                    Equals(CONNECTOR_PERMISSION_GROUP_ID, group_id),
                    Equals(CONNECTOR_PERMISSION_CONNECTOR_ID, update.connector_id),
                )
            )
        )
        await session.delete(self._connector_permissions, query)
        if update.permission_status == "enabled":
            await self._insert_connector_permission(session, group_id, update.connector_id)

    async def _update_capability_permission(
        self, session: DatabaseSession, group_id: str, update: CapabilityPermissionUpdate
    ) -> None:
        if update.permission_status == "enabled":
            await self._insert_capability_permission(session, group_id, update.capability)
            return
        query = DeleteQuery(
            AllOf(
                (
                    Equals(CAPABILITY_PERMISSION_GROUP_ID, group_id),
                    Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, update.capability.connector_id),
                    Equals(CAPABILITY_PERMISSION_KIND, update.capability.capability_kind),
                    Equals(CAPABILITY_PERMISSION_KEY, update.capability.capability_key),
                )
            )
        )
        await session.delete(self._capability_permissions, query)

    async def _insert_connector_permission(
        self, session: DatabaseSession, group_id: str, connector_id: str
    ) -> None:
        await session.insert(
            self._connector_permissions,
            InsertCommand(
                row=GroupConnectorPermissionRecord(group_id=group_id, connector_id=connector_id)
            ),
        )

    async def _insert_capability_permission(
        self, session: DatabaseSession, group_id: str, capability: ConnectorCapabilityRef
    ) -> None:
        await session.insert(
            self._capability_permissions,
            InsertCommand(
                row=GroupCapabilityPermissionRecord(
                    grant_id=uuid4().hex,
                    group_id=group_id,
                    connector_id=capability.connector_id,
                    capability_kind=capability.capability_kind,
                    capability_key=capability.capability_key,
                )
            ),
        )


async def _append_permission_changes(session: DatabaseSession, previous: GroupPermissionSet, current: GroupPermissionSet) -> None:
    for action, connectors, capabilities in (
        ("grant", set(current.connector_ids) - set(previous.connector_ids), set(current.capabilities) - set(previous.capabilities)),
        ("revoke", set(previous.connector_ids) - set(current.connector_ids), set(previous.capabilities) - set(current.capabilities)),
    ):
        for connector_id in sorted(connectors):
            await append_event_in_session(session, McpGroupPermissionChanged(
                group_id=current.group_id, action=action, target_kind="connector", connector_id=connector_id,
            ).to_messaging_event())
        for capability in sorted(capabilities, key=_capability_sort_key):
            await append_event_in_session(session, McpGroupPermissionChanged(
                group_id=current.group_id, action=action, target_kind=capability.capability_kind,
                connector_id=capability.connector_id, capability_kind=capability.capability_kind,
                capability_key=capability.capability_key,
                operation_name=capability.capability_key if capability.capability_kind == "tool" else None,
            ).to_messaging_event())
