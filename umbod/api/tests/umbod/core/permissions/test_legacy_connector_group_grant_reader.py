from uuid import uuid4
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.administrator.grants.group_grants import DatabaseAdministratorGrantReader
from umbod.core.group_grants.models import AgentGrantTarget, GroupGrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.group_grants.sources import GrantTargetNotFound
from umbod.core.groups.models import GroupInstance, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.permissions import ConnectorCapabilityRef, GroupPermissionSet
from umbod.core.permissions.authority import read_connector_grants_in_session
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_TABLE,
    CapabilityPermissionRecord,
    GroupConnectorPermissionRecord,
)
from umbod.core.persistence import Database, InsertCommand, TransactionMode


@pytest_asyncio.fixture
async def legacy_permissions() -> AsyncIterator[tuple[Database, GroupInstance, GroupInstance]]:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        groups = create_group_management(database)
        lookup = DatabaseGroupInstanceLookup(database)
        await groups.register_group(RegisterGroup(group_id=" team "))
        await groups.register_group(RegisterGroup(group_id="team"))
        group = await lookup.find_group_instance(" team ")
        other = await lookup.find_group_instance("team")
        assert group is not None
        assert other is not None
        async with database.session(mode=TransactionMode.READ_WRITE) as session:
            for group_id, connector_id in (
                (group.group_id, "workspace"), (group.group_id, "archive"), (other.group_id, "other")
            ):
                await session.insert(
                    CONNECTOR_PERMISSION_TABLE,
                    InsertCommand(row=GroupConnectorPermissionRecord(
                        group_id=group_id, connector_id=connector_id
                    )),
                )
            for kind, key in (("tool", "shared"), ("resource", "shared"), ("resource", "docs://intro")):
                await session.insert(
                    CAPABILITY_PERMISSION_TABLE,
                    InsertCommand(row=CapabilityPermissionRecord(
                        grant_id=uuid4().hex, target_kind="group", target_id=group.group_id,
                        connector_id="workspace",
                        capability_kind=kind,
                        capability_key=key,
                    )),
                )
        yield database, group, other
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_ordered_legacy_rows_map_to_distinct_explicit_group_grants(
    legacy_permissions: tuple[Database, GroupInstance, GroupInstance],
) -> None:
    database, group, _ = legacy_permissions
    snapshot = await DatabaseAdministratorGrantReader(database, registry=DEFAULT_TARGET_REGISTRY).read_group_grant_snapshot(
        group.group_id, "all"
    )
    assert snapshot.group == group
    grants = snapshot.assignments.grants
    assert tuple(
        (grant.resource.kind, grant.action, grant.resource.canonical_identity_fields())
        for grant in grants
    ) == (
        ("connector", "access", {"connector_id": "archive"}),
        ("connector", "access", {"connector_id": "workspace"}),
        ("connector_capability", "use", {
            "connector_id": "workspace", "capability_kind": "resource", "capability_key": "docs://intro"
        }),
        ("connector_capability", "use", {
            "connector_id": "workspace", "capability_kind": "resource", "capability_key": "shared"
        }),
        ("connector_capability", "use", {
            "connector_id": "workspace", "capability_kind": "tool", "capability_key": "shared"
        }),
    )


@pytest.mark.asyncio
async def test_group_capabilities_do_not_apply_to_another_instance_or_target_kind(
    legacy_permissions: tuple[Database, GroupInstance, GroupInstance],
) -> None:
    database, group, other = legacy_permissions
    async with database.read_session() as session:
        snapshot = await read_connector_grants_in_session(
            session, GroupGrantTarget(kind="group", instance_id=other.instance_id),
            registry=DEFAULT_TARGET_REGISTRY,
        )
        assert snapshot.direct == ()
        with pytest.raises(GrantTargetNotFound):
            await read_connector_grants_in_session(
                session, AgentGrantTarget(kind="agent", agent_id=group.instance_id),
                registry=DEFAULT_TARGET_REGISTRY,
            )


@pytest.mark.asyncio
async def test_group_instance_permission_read_preserves_byte_exact_group_and_order(
    legacy_permissions: tuple[Database, GroupInstance, GroupInstance],
) -> None:
    database, group, _ = legacy_permissions
    reader = await create_group_permission_store(database)

    assert await reader.list_group_permissions(group.group_id) == GroupPermissionSet(
        group_id=" team ",
        connector_ids=("archive", "workspace"),
        capabilities=(
            ConnectorCapabilityRef("workspace", "resource", "docs://intro"),
            ConnectorCapabilityRef("workspace", "resource", "shared"),
            ConnectorCapabilityRef("workspace", "tool", "shared"),
        ),
    )
