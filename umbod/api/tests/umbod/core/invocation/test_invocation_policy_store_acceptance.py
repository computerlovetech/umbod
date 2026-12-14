import pytest
import pytest_asyncio

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.invocation import (
    CONNECTOR_INVOCATION_POLICY_TABLE,
    ConnectorInvocationPolicyConflict,
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyRevisionConflict,
    ConnectorInvocationPolicyStore,
    ConnectorInvocationPolicyUpdate,
    ConnectorKind,
    DatabaseConnectorInvocationPolicyStore,
)
from umbod.core.invocation.policy import InMemoryConnectorInvocationPolicyStore


@pytest_asyncio.fixture(params=("memory", "database"))
async def policy_store(request: pytest.FixtureRequest) -> ConnectorInvocationPolicyStore:
    if request.param == "memory":
        return InMemoryConnectorInvocationPolicyStore()
    database = create_inmemory_runtime().database
    await database.ensure_schema((CONNECTOR_INVOCATION_POLICY_TABLE,))
    return DatabaseConnectorInvocationPolicyStore(database)


@pytest.mark.asyncio
@pytest.mark.parametrize('connector_kind', ['native', 'portable', 'downstream_mcp'])
async def test_compare_and_set_contract_is_atomic_for_every_connector_kind(
    connector_kind: ConnectorKind, policy_store: ConnectorInvocationPolicyStore,
) -> None:
    store = policy_store
    first = ConnectorInvocationPolicyKey(connector_kind, 'connector', 'first')
    second = ConnectorInvocationPolicyKey(connector_kind, 'connector', 'second')
    records = await store.compare_and_set_batch((ConnectorInvocationPolicyUpdate(first, 'ask', 0), ConnectorInvocationPolicyUpdate(second, 'direct', 0)))
    assert isinstance(records, tuple)
    assert tuple((record.revision for record in records)) == (1, 0)
    assert await store.get(second) is None
    unchanged = await store.compare_and_set_batch((ConnectorInvocationPolicyUpdate(first, 'ask', 1),))
    assert isinstance(unchanged, tuple)
    assert unchanged[0].revision == 1
    conflict = await store.compare_and_set_batch((
        ConnectorInvocationPolicyUpdate(second, 'ask', 0),
        ConnectorInvocationPolicyUpdate(first, 'direct', 0),
    ))
    assert conflict == ConnectorInvocationPolicyRevisionConflict((
        ConnectorInvocationPolicyConflict(first, 0, 'ask', 1),
    ))
    persisted = await store.list((first, second))
    assert tuple((record.mode if record is not None else None for record in persisted)) == ('ask', None)

@pytest.mark.asyncio
@pytest.mark.parametrize('connector_kind', ['native', 'portable', 'downstream_mcp'])
async def test_connector_deletion_removes_only_matching_policy_rows(connector_kind: ConnectorKind) -> None:
    database = create_inmemory_runtime().database
    await database.ensure_schema((CONNECTOR_INVOCATION_POLICY_TABLE,))
    store = DatabaseConnectorInvocationPolicyStore(database)
    deleted = ConnectorInvocationPolicyKey(connector_kind, 'deleted', 'tool')
    retained = ConnectorInvocationPolicyKey(connector_kind, 'retained', 'tool')
    await store.compare_and_set_batch((ConnectorInvocationPolicyUpdate(deleted, 'ask', 0), ConnectorInvocationPolicyUpdate(retained, 'ask', 0)))
    await store.delete_connector(connector_kind, 'deleted')
    assert await store.list((deleted, retained)) == (None, await store.get(retained))
