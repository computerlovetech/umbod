from messaging.events import McpGroupPermissionChanged
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.groups import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance, read_registered_group_ids
from umbod.core.permissions.stores.eligibility import grant_targets_in_session, permitted_exposure, validate_current_patch
from umbod.core.permissions.stores.capability_grants import apply_capability_updates
from umbod.core.permissions.domain import (
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionUpdate,
    GrantTargetSnapshot,
    GroupPermissionSet,
    _capability_sort_key,
    contains_managed_connector_grant,
)
from umbod.core.system_settings.provider_exposure import (
    ExposureRejection,
    read_exposure_state,
    revise_exposure,
    save_exposure_state,
)
from umbod.core.tool_exposure import ExposureState
from umbod.core.permissions.ports import ConnectorPermissionPatchWriteResult
from umbod.core.permissions.stores.grant_reader import read_group_permissions
from umbod.core.permissions.stores.schema import (
    CapabilityRecipient,
    CONNECTOR_PERMISSION_CONNECTOR_ID,
    CONNECTOR_PERMISSION_GROUP_ID,
    CONNECTOR_PERMISSION_TABLE,
    GroupConnectorPermissionRecord,
)
from umbod.core.permissions.stores.reads import (
    PermissionReadState,
    plan_capability_permission_reads,
    plan_connector_permission_reads,
)
from umbod.core.persistence import Database, DatabaseSession, ReadPlan, TransactionMode
from umbod.core.persistence.query import (
    AllOf,
    DeleteQuery,
    Equals,
    InsertCommand,
)


class GroupPermissionStoreService:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def list_group_permissions(self, group_id: str) -> GroupPermissionSet:
        async with self._database.read_session() as session:
            return await read_group_permissions(session, group_id)

    async def list_all_group_permissions(self) -> tuple[GroupPermissionSet, ...]:
        async with self._database.read_session() as session:
            group_ids = tuple(sorted(await read_registered_group_ids(session)))
            if not group_ids:
                return ()
            plan = ReadPlan()
            connectors = plan_connector_permission_reads(plan, group_ids)
            capabilities = plan_capability_permission_reads(plan, group_ids)
            results = await plan.execute(session)
        state = PermissionReadState(
            tuple(row for handle in connectors for row in results.get(handle)),
            tuple(row for handle in capabilities for row in results.get(handle)),
        )
        return tuple(state.for_group(group_id) for group_id in group_ids)

    async def grant_targets(self, patch: ConnectorPermissionPatch) -> GrantTargetSnapshot:
        async with self._database.read_session() as session:
            return await grant_targets_in_session(session, patch)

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
        recipient = CapabilityRecipient(target_kind="group", target_id=group.group_id)
        direct_only = await validate_current_patch(session, patch, targets, managed=False)
        if isinstance(direct_only, ConnectorPermissionPatchFailure):
            return direct_only
        exposures: dict[str, ExposureState] = {}
        for update in patch.exposures:
            if update.mode != "inherit" and not permitted_exposure(
                update.mode, direct_only=update.connector_id in direct_only,
            ):
                return ConnectorPermissionPatchFailure.DIRECT_TOOLS_REQUIRED
            current = await read_exposure_state(session, update.provider_key, "direct")
            change = revise_exposure(
                current, update.expected_revision, current.policy.with_group_override(group.group_id, update.mode),
            )
            if isinstance(change, ExposureRejection):
                return ConnectorPermissionPatchFailure(change.code)
            if change != current:
                exposures[update.provider_key] = change
        previous = await read_group_permissions(session, group.group_id)
        await _apply_patch(session, recipient, patch)
        current = await read_group_permissions(session, group.group_id)
        for key, state in exposures.items():
            await save_exposure_state(session, key, state)
        if previous == current and not exposures:
            return "unchanged"
        await _append_permission_changes(session, previous, current)
        return "changed"


async def _apply_patch(
    session: DatabaseSession, recipient: CapabilityRecipient, patch: ConnectorPermissionPatch
) -> None:
    for connector in patch.connectors:
        await _update_connector_permission(session, recipient.target_id, connector)
    await apply_capability_updates(session, recipient, patch.capabilities)


async def _update_connector_permission(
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
    await session.delete(CONNECTOR_PERMISSION_TABLE, query)
    if update.permission_status == "enabled":
        row = GroupConnectorPermissionRecord(group_id=group_id, connector_id=update.connector_id)
        await session.insert(CONNECTOR_PERMISSION_TABLE, InsertCommand(row=row))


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
