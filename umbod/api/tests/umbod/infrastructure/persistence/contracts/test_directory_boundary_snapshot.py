import asyncio
from uuid import uuid4

import pytest

from umbod.core.filesystem.models import (
    AccessGrant,
    DirectoryInheritance,
    Permission,
    Principal,
    PrincipalType,
)
from umbod.core.filesystem.stores.access_control import SessionAccessControl, SessionAccessReader
from umbod.core.filesystem.stores.authorization_facts import read_scoped_acls
from umbod.core.persistence import Database, TransactionMode
from umbod.infrastructure import create_access_control_driver
from umbod.infrastructure.persistence.schema_preparation import prepare_application_schema


@pytest.mark.asyncio
async def test_point_and_batch_reads_share_one_snapshot_across_boundary_and_grant_changes(
    database: Database,
) -> None:
    await prepare_application_schema(database)
    policies = create_access_control_driver(database=database)
    node_id = uuid4()
    grant = AccessGrant(
        node_id=node_id,
        principal=Principal(type=PrincipalType.USER, issuer="issuer", id="reader"),
        permissions={Permission.DISCOVER, Permission.READ},
        recursive=True,
    )
    await policies.add_grant(grant)

    async def isolate_directory() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            writer = SessionAccessControl(session)
            await writer.set_inheritance(node_id, DirectoryInheritance.INDEPENDENT)
            await writer.remove_grant(node_id, grant.principal)

    async with database.read_session() as session:
        reader = SessionAccessReader(session)
        assert await reader.get_inheritance(node_id) is DirectoryInheritance.INHERIT
        await asyncio.wait_for(isolate_directory(), timeout=5)
        _, grants, boundaries = await read_scoped_acls(session, (node_id,), marker_only=())
        assert [item.principal for item in grants] == [grant.principal]
        assert boundaries == frozenset()
        assert await reader.get_inheritance(node_id) is DirectoryInheritance.INHERIT

    async with database.read_session() as session:
        assert await SessionAccessReader(session).get_inheritance(node_id) is DirectoryInheritance.INDEPENDENT
        assert await read_scoped_acls(session, (node_id,), marker_only=()) == ((), (), frozenset({node_id}))

    await policies.set_inheritance(node_id, DirectoryInheritance.INHERIT)
    async with database.read_session() as session:
        assert await SessionAccessReader(session).get_inheritance(node_id) is DirectoryInheritance.INHERIT
        assert await read_scoped_acls(session, (node_id,), marker_only=()) == ((), (), frozenset())
