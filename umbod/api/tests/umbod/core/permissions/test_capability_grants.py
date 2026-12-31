from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.administrator.connector_configuration.managed_permissions import read_assignments
from umbod.core.connectors.sdk.managed.revision_additions import clear_added_access
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorCapabilityRef
from umbod.core.permissions.stores.capability_grants import apply_capability_updates
from umbod.core.permissions.stores.connector_grants import ConnectorGrantUsage, connector_grant_usage, has_connector_grants
from umbod.core.permissions.stores.group_usage import PermissionGroupUsage
from umbod.core.permissions.stores.reads import (
    plan_capability_permission_reads,
    read_capability_revision,
    read_capability_rows,
)
from umbod.core.permissions.stores.schema import CapabilityRecipient
from umbod.core.persistence import Database, TransactionMode
from umbod.core.persistence.plan import ReadPlan


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


async def test_agent_grant_blocks_connector_deletion_but_is_never_group_usage(database: Database) -> None:
    identifier = uuid4().hex
    agent = CapabilityRecipient(target_kind="agent", target_id=identifier)
    group = CapabilityRecipient(target_kind="group", target_id=identifier)
    update = CapabilityPermissionUpdate(ConnectorCapabilityRef("shared", "tool", "read"), "enabled")
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await apply_capability_updates(session, agent, (update,))
        assert not await PermissionGroupUsage(session).is_in_use(identifier)
        assert await read_capability_rows(session, group) == ()
        assert await read_capability_revision(session, group) == 0
        assert (await read_assignments(session, "shared")).grants == {}
        assert await connector_grant_usage(session, "shared", group_capabilities="all") == ConnectorGrantUsage(())
        assert await has_connector_grants(session, "shared")
        plan = ReadPlan()
        handle, = plan_capability_permission_reads(plan, (identifier,))
        assert (await plan.execute(session)).get(handle) == ()


@pytest.mark.parametrize("with_group", [False, True])
async def test_sdk_reintroduction_revokes_once_per_recipient_and_notifies_only_groups(
    database: Database, with_group: bool,
) -> None:
    connector = uuid4()
    identifier = sdk_permission_id(connector)
    agent = CapabilityRecipient(target_kind="agent", target_id=uuid4().hex)
    group = CapabilityRecipient(target_kind="group", target_id=agent.target_id)
    recipients = (agent, group) if with_group else (agent,)
    updates = (
        CapabilityPermissionUpdate(ConnectorCapabilityRef(identifier, "tool", "read"), "enabled"),
        CapabilityPermissionUpdate(ConnectorCapabilityRef(identifier, "prompt", "read"), "enabled"),
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for recipient in recipients:
            assert await apply_capability_updates(session, recipient, updates) == 1
            assert await apply_capability_updates(session, recipient, updates) == 1
        before = await read_capability_rows(session, agent)
        await clear_added_access(session, connector, frozenset({("tool", "read"), ("prompt", "read")}))
        for recipient in recipients:
            assert await read_capability_rows(session, recipient) == ()
            assert await read_capability_revision(session, recipient) == 2
        assert await apply_capability_updates(session, agent, updates) == 3
        assert await apply_capability_updates(session, agent, (), advance_on_noop=True) == 4
        after = await read_capability_rows(session, agent)
        assert len(after) == len(before) == 2
        assert {row.grant_id for row in before}.isdisjoint(row.grant_id for row in after)
    events = await DatabaseEventStream(database).list_after(0, 20)
    assert len(events) == (2 if with_group else 0)
    for entry in events:
        assert entry.event.event_type == "mcp.group_permission.changed"
        assert entry.event.metadata["action"] == "revoke"
        assert entry.event.metadata["group_id"] == group.target_id
