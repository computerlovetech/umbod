from fastapi import HTTPException

from umbod.core.groups import (
    GroupDeleted,
    GroupDeletionCheckUnavailable,
    GroupInUse,
    GroupManagementService,
    GroupMapped,
)
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)


async def delete_group_with_policy(
    group_id: str, management: GroupManagementService,
) -> GroupDeleted | GroupInUse:
    try:
        result = await management.delete_group_with_policy(group_id)
    except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
        result = GroupDeletionCheckUnavailable()
    if isinstance(result, GroupDeletionCheckUnavailable):
        raise HTTPException(status_code=503, detail=result.message)
    if isinstance(result, GroupMapped):
        raise HTTPException(status_code=409, detail=result.message)
    return result
