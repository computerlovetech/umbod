from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import register_group_with_grants
from tests.umbod.rest.user_catalogue.query_budget_support import (
    CountingDatabase,
    QueryCounts,
)
from umbod.core.groups.stores.registration import register_group_in_session
from umbod.core.groups.stores.schema import GROUP_TABLE
from umbod.core.permissions import CapabilityPermissionUpdate, ConnectorCapabilityRef, GroupPermissionSet
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.stores.capability_grants import apply_capability_updates
from umbod.core.permissions.stores.reads import PERMISSION_READ_BATCH_SIZE
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_TABLE,
    CapabilityRecipient,
)
from umbod.core.persistence import Database, TransactionMode

pytestmark = pytest.mark.asyncio

_SEARCH = ConnectorCapabilityRef("files", "tool", "search")
_LIST = ConnectorCapabilityRef("files", "tool", "list")


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


async def test_empty_catalogue_reads_only_registrations(database: Database) -> None:
    counts = QueryCounts()
    store = await create_group_permission_store(CountingDatabase(database, counts))

    assert await store.list_all_group_permissions() == ()
    assert counts.sessions == 1
    assert counts.reads == {GROUP_TABLE.name: 1}


async def test_one_snapshot_batches_registered_groups_and_isolates_recipient_kinds(database: Database) -> None:
    empty = tuple(f"middle-{index:04}" for index in range(PERMISSION_READ_BATCH_SIZE - 1))
    await register_group_with_grants(database, "z", ("mail", "files"), (_SEARCH, _LIST))
    await register_group_with_grants(database, "a", ("calendar",), (_LIST,))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for group_id in reversed(empty):
            await register_group_in_session(session, group_id)
        await apply_capability_updates(
            session, CapabilityRecipient(target_kind="agent", target_id="a"),
            (CapabilityPermissionUpdate(_SEARCH, "enabled"),),
        )
    counts = QueryCounts()
    store = await create_group_permission_store(CountingDatabase(database, counts))

    assert await store.list_all_group_permissions() == (
        GroupPermissionSet("a", ("calendar",), (_LIST,)),
        *(GroupPermissionSet(group_id, (), ()) for group_id in empty),
        GroupPermissionSet("z", ("files", "mail"), (_LIST, _SEARCH)),
    )
    assert counts.sessions == 1
    assert counts.reads == {
        GROUP_TABLE.name: 1,
        CONNECTOR_PERMISSION_TABLE.name: 2,
        CAPABILITY_PERMISSION_TABLE.name: 2,
    }
