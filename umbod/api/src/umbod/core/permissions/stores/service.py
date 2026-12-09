from messaging.events import McpGroupPermissionChanged
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.groups import GroupInstance, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.registration import register_group_in_session
from umbod.core.connectors.portable.managed.pinned_source import require_managed_permission_target
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionUpdate,
    GroupPermissionSet,
    GroupPermissionSummary,
    SaveGroupPermissionsRequest,
    UpdateGroupPermissionsRequest,
    _capability_sort_key,
)
from umbod.core.permissions.grants import (
    ConnectorCapabilityResource,
    ConnectorGroupGrant,
    ConnectorResource,
)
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
            return _permission_set_from_grants(group.group_id, grants)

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

    async def register_group(self, group_id: str) -> None:
        await create_group_management(self._database).register_group(RegisterGroup(group_id=group_id))

    async def update_group_permissions(self, request: UpdateGroupPermissionsRequest) -> None:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            previous = await self.list_group_permissions_in_session(session, request.group_id)
            await self.update_group_permissions_in_session(session, request)
            current = await self.list_group_permissions_in_session(session, request.group_id)
            await _append_permission_changes(session, previous, current)

    async def update_group_permissions_in_session(
        self,
        session: DatabaseSession,
        request: UpdateGroupPermissionsRequest,
    ) -> None:
        await register_group_in_session(session, request.group_id)
        for connector in request.connectors:
            await self._update_connector_permission(session, request.group_id, connector)
        for capability in request.capabilities:
            await self._update_capability_permission(session, request.group_id, capability)

    async def save_group_permissions(self, request: SaveGroupPermissionsRequest) -> None:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            previous = await self.list_group_permissions_in_session(session, request.group_id)
            await register_group_in_session(session, request.group_id)
            await session.delete(
                self._connector_permissions,
                DeleteQuery(Equals(CONNECTOR_PERMISSION_GROUP_ID, request.group_id)),
            )
            await session.delete(
                self._capability_permissions,
                DeleteQuery(Equals(CAPABILITY_PERMISSION_GROUP_ID, request.group_id)),
            )
            for connector_id in sorted(request.connector_ids):
                await self._insert_connector_permission(session, request.group_id, connector_id)
            for capability in sorted(request.capabilities, key=_capability_sort_key):
                await self._insert_capability_permission(session, request.group_id, capability)
            current = await self.list_group_permissions_in_session(session, request.group_id)
            await _append_permission_changes(session, previous, current)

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
        if update.permission_status == "enabled":
            await self._insert_capability_permission(session, group_id, update.capability)

    async def _insert_connector_permission(
        self, session: DatabaseSession, group_id: str, connector_id: str
    ) -> None:
        await require_managed_permission_target(session, connector_id)
        await session.insert(
            self._connector_permissions,
            InsertCommand(
                row=GroupConnectorPermissionRecord(group_id=group_id, connector_id=connector_id)
            ),
        )

    async def _insert_capability_permission(
        self, session: DatabaseSession, group_id: str, capability: ConnectorCapabilityRef
    ) -> None:
        await require_managed_permission_target(session, capability.connector_id)
        await session.insert(
            self._capability_permissions,
            InsertCommand(
                row=GroupCapabilityPermissionRecord(
                    group_id=group_id,
                    connector_id=capability.connector_id,
                    capability_kind=capability.capability_kind,
                    capability_key=capability.capability_key,
                )
            ),
        )


def _permission_set_from_grants(
    group_id: str, grants: tuple[ConnectorGroupGrant, ...]
) -> GroupPermissionSet:
    return GroupPermissionSet(
        group_id=group_id,
        connector_ids=tuple(
            grant.resource.connector_id
            for grant in grants
            if isinstance(grant.resource, ConnectorResource)
        ),
        capabilities=tuple(
            ConnectorCapabilityRef(
                connector_id=grant.resource.connector_id,
                capability_kind=grant.resource.capability_kind,
                capability_key=grant.resource.capability_key,
            )
            for grant in grants
            if isinstance(grant.resource, ConnectorCapabilityResource)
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
