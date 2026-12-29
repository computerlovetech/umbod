import pytest

from umbod.core.filesystem.models import DirectoryInheritance, NodeId
from umbod.core.filesystem.stores.authorization_facts import read_scoped_acls
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import create_access_control_driver


@pytest.mark.asyncio
async def test_scoped_boundaries_span_batches_and_clear_only_the_requested_node(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    policies = create_access_control_driver(database=database)
    scope = tuple(NodeId(int=index) for index in range(1, 202))
    unrelated = NodeId(int=202)
    for node_id in (scope[0], scope[-1], unrelated):
        await policies.set_inheritance(node_id, DirectoryInheritance.INDEPENDENT)
    async with database.read_session() as session:
        _, _, boundaries = await read_scoped_acls(session, scope, marker_only=())
    assert boundaries == frozenset({scope[0], scope[-1]})

    await policies.clear_node(scope[0])
    assert await policies.get_inheritance(scope[0]) is DirectoryInheritance.INHERIT
    assert await policies.get_inheritance(scope[-1]) is DirectoryInheritance.INDEPENDENT
    async with database.read_session() as session:
        _, _, boundaries = await read_scoped_acls(session, scope, marker_only=())
    assert boundaries == frozenset({scope[-1]})
