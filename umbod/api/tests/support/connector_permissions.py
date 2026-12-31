from collections.abc import Iterable

from tests.support.explicit_group_grants import register_group_instance
from umbod.core.groups import GroupInstance
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    ConnectorPermissionUpdate,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import Database


async def register_group_with_grants(
    database: Database,
    group_id: str,
    connector_ids: Iterable[str],
    capabilities: Iterable[ConnectorCapabilityRef],
) -> GroupInstance:
    group = await register_group_instance(database, group_id)
    patch = ConnectorPermissionPatch(
        connectors=tuple(ConnectorPermissionUpdate(connector_id, "enabled") for connector_id in connector_ids),
        capabilities=tuple(CapabilityPermissionUpdate(capability, "enabled") for capability in capabilities),
    )
    await patch_group_permissions(database, group, patch)
    return group


async def patch_group_permissions(
    database: Database, group: GroupInstance, patch: ConnectorPermissionPatch,
) -> None:
    store = await create_group_permission_store(database)
    targets = await store.grant_targets(patch)
    result = await store.write_existing_group_permissions(group, patch, targets)
    assert result in ("changed", "unchanged")
