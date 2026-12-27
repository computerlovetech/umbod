from uuid import uuid4
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.groups import delete_group
from umbod.core.groups import GroupDeleted
from umbod.core.groups.models import GroupInstance, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.permissions import ConnectorCapabilityRef, GroupPermissionSet
from umbod.core.permissions.factories import create_group_instance_permission_reader
from umbod.core.permissions.stores.grant_reader import resolve_connector_group_grant_reader
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_TABLE,
    GroupCapabilityPermissionRecord,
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
                    InsertCommand(row=GroupCapabilityPermissionRecord(
                        grant_id=uuid4().hex, group_id=group.group_id,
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
    async with database.read_session() as session:
        reader = await resolve_connector_group_grant_reader(
            session, group, CONNECTOR_PERMISSION_TABLE, CAPABILITY_PERMISSION_TABLE
        )
        assert reader is not None
        grants = await reader.list_for_group(group.instance_id)

    assert {grant.group_instance_id for grant in grants} == {group.instance_id}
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
async def test_bound_reader_returns_no_grants_for_another_group_instance(
    legacy_permissions: tuple[Database, GroupInstance, GroupInstance],
) -> None:
    database, group, other = legacy_permissions
    async with database.read_session() as session:
        reader = await resolve_connector_group_grant_reader(
            session, group, CONNECTOR_PERMISSION_TABLE, CAPABILITY_PERMISSION_TABLE
        )
        assert reader is not None
        assert await reader.list_for_group(other.instance_id) == ()


@pytest.mark.asyncio
async def test_retired_instance_cannot_read_replacement_groups_legacy_assignments(
    legacy_permissions: tuple[Database, GroupInstance, GroupInstance],
) -> None:
    database, _, _ = legacy_permissions
    groups = create_group_management(database)
    lookup = DatabaseGroupInstanceLookup(database)
    request = RegisterGroup(group_id="recreated")
    await groups.register_group(request)
    retired = await lookup.find_group_instance(request.group_id)
    assert retired is not None
    assert await delete_group(database, request.group_id) == GroupDeleted()
    await groups.register_group(request)
    current = await lookup.find_group_instance(request.group_id)
    assert current is not None and current.instance_id != retired.instance_id
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(
            CONNECTOR_PERMISSION_TABLE,
            InsertCommand(row=GroupConnectorPermissionRecord(
                group_id=request.group_id, connector_id="newly-granted"
            )),
        )

    async with database.read_session() as session:
        assert await resolve_connector_group_grant_reader(
            session, retired, CONNECTOR_PERMISSION_TABLE, CAPABILITY_PERMISSION_TABLE
        ) is None
        reader = await resolve_connector_group_grant_reader(
            session, current, CONNECTOR_PERMISSION_TABLE, CAPABILITY_PERMISSION_TABLE
        )
        assert reader is not None
        grants = await reader.list_for_group(current.instance_id)
        assert tuple(grant.resource.connector_id for grant in grants) == ("newly-granted",)


@pytest.mark.asyncio
async def test_group_instance_permission_read_preserves_byte_exact_group_and_order(
    legacy_permissions: tuple[Database, GroupInstance, GroupInstance],
) -> None:
    database, group, _ = legacy_permissions
    reader = create_group_instance_permission_reader(database)

    assert await reader.read_for_group_instance(group) == GroupPermissionSet(
        group_id=" team ",
        connector_ids=("archive", "workspace"),
        capabilities=(
            ConnectorCapabilityRef("workspace", "resource", "docs://intro"),
            ConnectorCapabilityRef("workspace", "resource", "shared"),
            ConnectorCapabilityRef("workspace", "tool", "shared"),
        ),
    )
