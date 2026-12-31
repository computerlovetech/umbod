import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import register_group_with_grants
from tests.support.explicit_group_grants import register_group_instance
from tests.support.groups import delete_group
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.administrator.grants.group_grants import DatabaseAdministratorGrantReader
from umbod.core.group_grants import GroupGrantTarget
from umbod.core.group_grants.sources import GrantTargetNotFound
from umbod.core.permissions.authority import read_connector_grants_in_session
from umbod.core.permissions import (
    ConnectorCapabilityRef,
    GroupPermissionSet,
)
from umbod.core.permissions.factories import create_group_permission_store


@pytest.mark.asyncio
async def test_instance_reader_does_not_follow_permissions_to_a_replacement_group() -> None:
    runtime = await prepared_inmemory_runtime()
    group_id = "build-agent"
    try:
        reader = DatabaseAdministratorGrantReader(runtime.database, registry=DEFAULT_TARGET_REGISTRY)
        original = await register_group_instance(runtime.database, group_id)
        await delete_group(runtime.database, group_id)
        operation = ConnectorCapabilityRef(
            connector_id="workspace", capability_kind="tool", capability_key="build"
        )
        replacement = await register_group_with_grants(runtime.database, group_id, ("workspace",), (operation,))

        async with runtime.database.read_session() as session:
            with pytest.raises(GrantTargetNotFound):
                await read_connector_grants_in_session(
                    session, GroupGrantTarget(kind="group", instance_id=original.instance_id),
                    registry=DEFAULT_TARGET_REGISTRY,
                )
            current = await read_connector_grants_in_session(
                session, GroupGrantTarget(kind="group", instance_id=replacement.instance_id),
                registry=DEFAULT_TARGET_REGISTRY,
            )
        assert current.direct == (operation,)
        snapshot = await reader.read_group_grant_snapshot(group_id, "connector")
        assert snapshot.group == replacement
        (connector,) = snapshot.assignments.grants
        assert connector.resource.canonical_identity_fields() == {"connector_id": "workspace"}
        store = await create_group_permission_store(runtime.database)
        assert await store.list_group_permissions(group_id) == GroupPermissionSet(
            group_id=group_id, connector_ids=("workspace",), capabilities=(operation,)
        )
    finally:
        await runtime.shutdown()
