from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from tests.support.messaging import reject_database_event_appends
from umbod.core.persistence import Database
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.permissions import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionUpdate,
    GroupPermissionStore,
    UpdateGroupPermissionsRequest,
)
from umbod.core.permissions.domain import PermissionStatus
from umbod.core.permissions.factories import create_group_permission_store


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ("enabled", "disabled"), ids=("grant", "revoke"))
async def test_permission_event_append_failure_rolls_back_grants(
    database: Database, monkeypatch: pytest.MonkeyPatch, status: PermissionStatus,
) -> None:
    store: GroupPermissionStore = await create_group_permission_store(database)
    capability = ConnectorCapabilityRef(connector_id="test", capability_kind="tool", capability_key="echo")
    if status == "disabled":
        await store.update_group_permissions(permission_grants("readers", ("test",), (capability,)))
    previous = await store.list_group_permissions("readers")
    if status == "disabled":
        assert previous.connector_ids == ("test",)
        assert previous.capabilities == (capability,)
    events = DatabaseEventStream(database)
    previous_events = await events.list_after(0, 100)
    reject_database_event_appends(database, monkeypatch)
    command = UpdateGroupPermissionsRequest(
        group_id="readers",
        connectors=(ConnectorPermissionUpdate(connector_id="test", permission_status=status),),
        capabilities=(CapabilityPermissionUpdate(capability=capability, permission_status=status),),
    )
    with pytest.raises(RuntimeError, match="event append failed"):
        await store.update_group_permissions(command)
    assert await store.list_group_permissions("readers") == previous
    assert await events.list_after(0, 100) == previous_events


@pytest.mark.asyncio
async def test_permission_mutations_publish_once_and_noop_updates_publish_nothing(database: Database) -> None:
    store: GroupPermissionStore = await create_group_permission_store(database)
    command = UpdateGroupPermissionsRequest(
        group_id="readers",
        connectors=(ConnectorPermissionUpdate(connector_id="test", permission_status="enabled"),),
        capabilities=(),
    )
    await store.update_group_permissions(command)
    await store.update_group_permissions(command)
    events = await DatabaseEventStream(database).list_after(0, 100)
    assert len(events) == 1
    assert events[0].event.event_type == "mcp.group_permission.changed"
    assert events[0].event.metadata["action"] == "grant"
