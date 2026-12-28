from uuid import uuid4

from tests.support.connector_permissions import permission_grants
from umbod.core.permissions.domain import GroupPermissionSet
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE, CONNECTOR_PERMISSION_TABLE, GroupCapabilityPermissionRecord, GroupConnectorPermissionRecord,
)
from umbod.core.persistence import Database, InsertCommand, TransactionMode


async def seed_existing_sdk_grants(database: Database, permissions: GroupPermissionSet) -> None:
    store = await create_group_permission_store(database)
    await store.update_group_permissions(permission_grants(
        permissions.group_id, (), (),
    ))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for capability in permissions.capabilities:
            await session.insert(CAPABILITY_PERMISSION_TABLE, InsertCommand(row=GroupCapabilityPermissionRecord(
                grant_id=uuid4().hex, group_id=permissions.group_id, connector_id=capability.connector_id,
                capability_kind=capability.capability_kind, capability_key=capability.capability_key,
            )))
        for connector_id in permissions.connector_ids:
            await session.insert(CONNECTOR_PERMISSION_TABLE, InsertCommand(row=GroupConnectorPermissionRecord(
                group_id=permissions.group_id, connector_id=connector_id,
            )))
