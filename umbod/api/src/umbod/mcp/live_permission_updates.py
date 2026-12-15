from umbod.core.persistence import Database
from umbod.core.permissions.factories import create_group_permission_store
from dataclasses import dataclass
from typing import Protocol

from umbod.core.permissions import (
    ConnectorCapabilityPermission,
    GroupPermissionReader,
    GroupPermissionSet,
    GroupPermissionSummary,
    InMemoryGroupConnectorToolPermissions,
)


@dataclass(frozen=True)
class PermissionRuntimeSyncResult:
    latest_known_state_applied: bool
    clients_notified: bool


class PermissionStateReloader(Protocol):
    async def reload_group_permissions(self) -> bool: ...


class ToolListChangeNotifier(Protocol):
    def notify_tool_list_changed(self) -> bool: ...

    def notify_prompt_list_changed(self) -> bool: ...

    def notify_resource_list_changed(self) -> bool: ...


class DatabaseGroupPermissionReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def list_group_identifiers(self) -> tuple[GroupPermissionSummary, ...]:
        store = await create_group_permission_store(self._database)
        return await store.list_group_identifiers()

    async def list_group_permissions(self, group_id: str) -> GroupPermissionSet:
        store = await create_group_permission_store(self._database)
        return await store.list_group_permissions(group_id)

    async def list_all_group_permissions(self) -> tuple[GroupPermissionSet, ...]:
        store = await create_group_permission_store(self._database)
        return await store.list_all_group_permissions()


class GroupPermissionStateReloader:
    def __init__(
        self,
        *,
        permission_reader: GroupPermissionReader,
        runtime_permissions: InMemoryGroupConnectorToolPermissions,
    ) -> None:
        self._permission_reader = permission_reader
        self._runtime_permissions = runtime_permissions

    async def reload_group_permissions(self) -> bool:
        permission_sets = await self._permission_reader.list_all_group_permissions()
        connector_grants_by_group = {
            permission_set.group_id: permission_set.connector_ids
            for permission_set in permission_sets
        }
        capability_grants_by_group = {
            permission_set.group_id: tuple(
                ConnectorCapabilityPermission(
                    connector_id=capability.connector_id,
                    capability_kind=capability.capability_kind,
                    capability_key=capability.capability_key,
                )
                for capability in permission_set.capabilities
            )
            for permission_set in permission_sets
        }
        self._runtime_permissions.replace_group_permissions(
            connector_grants_by_group, capability_grants_by_group
        )
        return True


class RuntimeGroupPermissionSynchronizer:
    def __init__(
        self,
        permission_state_reloader: PermissionStateReloader,
        client_notifier: ToolListChangeNotifier,
    ) -> None:
        self._permission_state_reloader = permission_state_reloader
        self._client_notifier = client_notifier

    async def sync_group_permissions(self) -> PermissionRuntimeSyncResult:
        latest_known_state_applied = (
            await self._permission_state_reloader.reload_group_permissions()
        )
        clients_notified = False
        if latest_known_state_applied:
            tool_notified = self._client_notifier.notify_tool_list_changed()
            prompt_notified = self._client_notifier.notify_prompt_list_changed()
            resource_notified = self._client_notifier.notify_resource_list_changed()
            clients_notified = tool_notified or prompt_notified or resource_notified
        return PermissionRuntimeSyncResult(
            latest_known_state_applied=latest_known_state_applied,
            clients_notified=clients_notified,
        )
