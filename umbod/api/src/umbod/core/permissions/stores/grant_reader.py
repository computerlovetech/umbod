from umbod.core.permissions.domain import GroupPermissionSet
from umbod.core.persistence.ports import ReadSession

from .reads import read_connector_capabilities, read_connector_ids


async def read_group_permissions(
    session: ReadSession,
    group_id: str,
) -> GroupPermissionSet:
    return GroupPermissionSet(
        group_id=group_id,
        connector_ids=await read_connector_ids(session, group_id),
        capabilities=await read_connector_capabilities(session, group_id),
    )
