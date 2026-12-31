import pytest

from tests.umbod.core.permissions.connector_grants.persisted_targets import (
    prepare_targets,
    verify_reloaded_grants,
    verify_removal,
)
from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.infrastructure.persistence.postgresql.schema_preparation import migrate_postgresql_schema


@pytest.mark.asyncio
async def test_registered_recipients_reopen_and_remove_only_their_own_assignments() -> None:
    async with postgresql_namespace() as namespace:
        async with namespace.open_database() as database:
            await migrate_postgresql_schema(database, namespace.schema)
            state = await prepare_targets(database)
        async with namespace.open_database() as reopened:
            await verify_reloaded_grants(reopened, state)
            await verify_removal(reopened, state)
