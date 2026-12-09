from tests.persistence_runtime import create_inmemory_runtime
import pytest
from tests.support.connector_permissions import permission_grants
from umbod.mcp.connectors.openapi import DatabaseGroupPermissionReaderFactory

@pytest.mark.asyncio
async def test_group_permission_readers_share_runtime_database_state() -> None:
    database = create_inmemory_runtime().database
    factory = DatabaseGroupPermissionReaderFactory(database)
    writer = await factory.create()
    reader = await factory.create()
    await writer.update_group_permissions(permission_grants(group_id='engineering', connector_ids=('slack',), capabilities=()))
    permissions = await reader.list_group_permissions('engineering')
    assert permissions.connector_ids == ('slack',)
