from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from umbod.core.callers import GroupMembership
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.permissions import (
    CapabilityPermissionUpdate,
    ConnectorPermissionUpdate,
    ConnectorToolPermission,
    ConnectorToolRef,
    InMemoryGroupConnectorToolPermissions,
    UpdateGroupPermissionsRequest,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import Database
from umbod.mcp.live_permission_updates import (
    DatabaseGroupPermissionReader,
    GroupPermissionStateReloader,
    PermissionRuntimeSyncResult,
    RuntimeGroupPermissionSynchronizer,
)


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


class RecordingPermissionStateReloader:
    def __init__(self, applied_latest_state: bool, fail: bool) -> None:
        self.applied_latest_state = applied_latest_state
        self.fail = fail

    async def reload_group_permissions(self) -> bool:
        if self.fail:
            raise RuntimeError("permission state unavailable")
        self.applied_latest_state = True
        return True


class RecordingToolListChangeNotifier:
    def __init__(self, notifications: int, notify_result: bool) -> None:
        self.notifications = notifications
        self.notify_result = notify_result

    def notify_tool_list_changed(self) -> bool:
        self.notifications += 1
        return self.notify_result

    def notify_prompt_list_changed(self) -> bool:
        return self.notify_result

    def notify_resource_list_changed(self) -> bool:
        return self.notify_result


@pytest.mark.asyncio
async def test_sync_applies_tool_and_connector_grants_then_revokes_them_for_an_initially_empty_group(
    database: Database,
) -> None:
    group_id = "engineering"
    await create_group_management(database).register_group(RegisterGroup(group_id=group_id))
    store = await create_group_permission_store(database)
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",))
    reloader = GroupPermissionStateReloader(
        permission_reader=DatabaseGroupPermissionReader(database), runtime_permissions=permissions,
    )
    notifier = RecordingToolListChangeNotifier(notifications=0, notify_result=True)
    synchronizer = RuntimeGroupPermissionSynchronizer(reloader, notifier)
    membership = GroupMembership(group_ids=(group_id,))
    tool = ConnectorToolRef("github", "create_issue").as_capability()
    expected = {ConnectorToolPermission("github", "create_issue")}

    await synchronizer.sync_group_permissions()
    assert permissions.allowed_connector_ids(membership) == set()
    assert permissions.allowed_tools(membership) == set()

    await store.update_group_permissions(permission_grants(group_id, (), (tool,)))
    await synchronizer.sync_group_permissions()
    assert permissions.explicitly_granted_connector_ids(membership) == set()
    assert permissions.allowed_connector_ids(membership) == {"github"}
    assert permissions.allowed_tools(membership) == expected

    await store.update_group_permissions(permission_grants(group_id, ("github",), ()))
    await synchronizer.sync_group_permissions()
    assert permissions.explicitly_granted_connector_ids(membership) == {"github"}
    assert permissions.allowed_connector_ids(membership) == {"github"}
    assert permissions.allowed_tools(membership) == expected

    await store.update_group_permissions(
        UpdateGroupPermissionsRequest(
            group_id,
            (ConnectorPermissionUpdate("github", "disabled"),),
            (CapabilityPermissionUpdate(tool, "disabled"),),
        )
    )
    await synchronizer.sync_group_permissions()
    assert permissions.allowed_connector_ids(membership) == set()
    assert permissions.allowed_tools(membership) == set()


@pytest.mark.asyncio
async def test_live_permission_update_reloads_latest_known_state_and_notifies_clients() -> None:
    reloader = RecordingPermissionStateReloader(applied_latest_state=False, fail=False)
    notifier = RecordingToolListChangeNotifier(notifications=0, notify_result=True)
    synchronizer = RuntimeGroupPermissionSynchronizer(permission_state_reloader=reloader, client_notifier=notifier)

    result = await synchronizer.sync_group_permissions()

    assert result == PermissionRuntimeSyncResult(
        latest_known_state_applied=True, clients_notified=True
    )
    assert result.latest_known_state_applied is True
    assert result.clients_notified is True
    assert reloader.applied_latest_state is True
    assert notifier.notifications == 1


@pytest.mark.asyncio
async def test_runtime_does_not_notify_clients_when_latest_known_state_cannot_be_applied() -> None:
    reloader = RecordingPermissionStateReloader(applied_latest_state=False, fail=True)
    notifier = RecordingToolListChangeNotifier(notifications=0, notify_result=True)
    synchronizer = RuntimeGroupPermissionSynchronizer(permission_state_reloader=reloader, client_notifier=notifier)

    with pytest.raises(RuntimeError, match="permission state unavailable"):
        await synchronizer.sync_group_permissions()

    assert reloader.applied_latest_state is False
    assert notifier.notifications == 0
