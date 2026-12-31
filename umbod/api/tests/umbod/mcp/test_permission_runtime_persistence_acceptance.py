from collections.abc import AsyncIterator

from umbod.core.callers import GroupMembership
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.stores.service import GroupPermissionStoreService
from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import patch_group_permissions, register_group_with_grants
from umbod.core.persistence import Database
import pytest
import pytest_asyncio
from umbod.core.permissions import ConnectorToolPermission, ConnectorToolRef, InMemoryGroupConnectorToolPermissions
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorPermissionPatch
from umbod.mcp.live_permission_updates import GroupPermissionStateReloader


def _new_runtime(store: GroupPermissionStoreService) -> tuple[InMemoryGroupConnectorToolPermissions, GroupPermissionStateReloader]:
    runtime_permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=('groups',))
    reloader = GroupPermissionStateReloader(permission_reader=store, runtime_permissions=runtime_permissions)
    return (runtime_permissions, reloader)

@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_persisted_permissions_are_visible_to_runtime_after_store_recreation(database: Database) -> None:
    tool = ConnectorToolRef('github', 'list_repositories')
    await register_group_with_grants(database, "engineering", (), (tool.as_capability(),))
    reopened_store = await create_group_permission_store(database)
    (runtime_permissions, reloader) = _new_runtime(reopened_store)
    await reloader.reload_group_permissions()
    assert runtime_permissions.allowed_tools(GroupMembership(group_ids=('engineering',))) == {ConnectorToolPermission('github', 'list_repositories')}

@pytest.mark.asyncio
async def test_revoked_permission_is_hidden_from_runtime_after_reload(database: Database) -> None:
    store = await create_group_permission_store(database)
    tool = ConnectorToolRef('github', 'create_issue')
    group = await register_group_with_grants(database, "engineering", (), (tool.as_capability(),))
    (runtime_permissions, reloader) = _new_runtime(store)
    membership = GroupMembership(group_ids=('engineering',))
    await reloader.reload_group_permissions()
    assert runtime_permissions.allowed_tools(membership) == {ConnectorToolPermission('github', 'create_issue')}
    await patch_group_permissions(database, group, ConnectorPermissionPatch(
        connectors=(), capabilities=(CapabilityPermissionUpdate(tool.as_capability(), "disabled"),),
    ))
    await reloader.reload_group_permissions()
    assert runtime_permissions.allowed_tools(membership) == set()
