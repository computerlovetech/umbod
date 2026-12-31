from umbod.core.permissions.management import ExistingGroupPermissionPatchService
from umbod.core.permissions.ports import (
    ConnectorCapabilityPermissionCatalog,
    ExistingGroupPermissionPatcher,
    GroupPermissionStore,
    PermissionChangeNotifier,
)
from umbod.core.permissions.stores.service import GroupPermissionStoreService
from umbod.core.persistence import Database


async def create_group_permission_store(database: Database) -> GroupPermissionStore:
    return GroupPermissionStoreService(database)


def create_existing_group_permission_patcher(
    database: Database,
    catalog: ConnectorCapabilityPermissionCatalog,
    notifier: PermissionChangeNotifier,
) -> ExistingGroupPermissionPatcher:
    return ExistingGroupPermissionPatchService(
        GroupPermissionStoreService(database), catalog, notifier
    )
