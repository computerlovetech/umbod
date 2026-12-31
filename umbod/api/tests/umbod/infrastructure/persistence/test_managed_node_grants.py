from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.core.filesystem import AccessGrant, Permission
from umbod.core.filesystem.models import managed_principal
from umbod.core.group_grants.models import GrantTarget
from umbod.core.persistence import Database
from umbod.infrastructure import create_access_control_driver
from umbod.infrastructure.persistence.postgresql.schema_preparation import migrate_postgresql_schema


async def _verify_reopened_grants(open_database: Callable[[], AbstractAsyncContextManager[Database]]) -> None:
    identifier = uuid4().hex
    grants = [
        AccessGrant(
            node_id=uuid4(), principal=managed_principal(GrantTarget(kind=kind, target_id=identifier), issuer),
            permissions={Permission.DISCOVER, Permission.WRITE}, recursive=True,
        )
        for kind, issuer in (("agent", "local"), ("recipient_test", "local"), ("recipient_test", "other"))
    ]
    async with open_database() as database:
        writer = create_access_control_driver(database=database)
        for grant in grants:
            await writer.add_grant(grant)

    async with open_database() as reopened:
        reader = create_access_control_driver(database=reopened)
        for grant in grants:
            assert await reader.list_grants(grant.node_id) == [grant]
            assert await reader.list_granted_node_ids(frozenset({grant.principal})) == {grant.node_id}


@pytest.mark.asyncio
async def test_sqlite_reopens_node_grants_by_exact_kind_and_issuer(tmp_path: Path) -> None:
    @asynccontextmanager
    async def open_database() -> AsyncIterator[Database]:
        runtime = await prepared_sqlite_runtime(tmp_path / "shares.sqlite")
        try:
            yield runtime.database
        finally:
            await runtime.shutdown()

    await _verify_reopened_grants(open_database)


@pytest.mark.asyncio
async def test_postgresql_reopens_node_grants_by_exact_kind_and_issuer() -> None:
    async with postgresql_namespace() as namespace:
        async with namespace.open_database() as database:
            await migrate_postgresql_schema(database, namespace.schema)
        await _verify_reopened_grants(namespace.open_database)
