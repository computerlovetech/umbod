from uuid import uuid4

from tests.support.explicit_group_grants import register_group_instance
from umbod.core.permissions.domain import GroupPermissionSet
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE, CONNECTOR_PERMISSION_TABLE, CapabilityPermissionRecord, GroupConnectorPermissionRecord,
)
from umbod.core.persistence import Database, InsertCommand, TransactionMode


async def seed_existing_sdk_grants(database: Database, permissions: GroupPermissionSet) -> None:
    await register_group_instance(database, permissions.group_id)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for capability in permissions.capabilities:
            await session.insert(CAPABILITY_PERMISSION_TABLE, InsertCommand(row=CapabilityPermissionRecord(
                grant_id=uuid4().hex, target_kind="group", target_id=permissions.group_id, connector_id=capability.connector_id,
                capability_kind=capability.capability_kind, capability_key=capability.capability_key,
            )))
        for connector_id in permissions.connector_ids:
            await session.insert(CONNECTOR_PERMISSION_TABLE, InsertCommand(row=GroupConnectorPermissionRecord(
                group_id=permissions.group_id, connector_id=connector_id,
            )))
