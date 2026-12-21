from typing import assert_never

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.groups.models import (
    Group,
    GroupAlreadyExists,
    GroupDeletionCheckUnavailable,
    GroupDeletionRejection,
    GroupInUse,
    GroupMapped,
    GroupNotFound,
    GroupRevisionConflict,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
)
from umbod.core.groups.service import GroupManagementService
from umbod.core.responses import RetryAdvice
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected


def _rejected(code: str, message: str, retry: RetryAdvice) -> BuiltinToolRejected:
    operation_rejected_before_work()
    return operation_rejected(code, message, retry)


def group_rejection(result: GroupDeletionRejection) -> BuiltinToolRejected:
    match result:
        case GroupNotFound():
            return _rejected(
                "group_not_found",
                "Group not found. Use an exact ID from list_groups.",
                RetryAdvice.AFTER_CORRECTION,
            )
        case GroupRevisionConflict():
            return _rejected(
                "group_revision_conflict",
                "The group changed. List groups again and review its current revision.",
                RetryAdvice.AFTER_CORRECTION,
            )
        case GroupInUse():
            return _rejected(
                "group_in_use", result.message, RetryAdvice.AFTER_CORRECTION
            )
        case GroupMapped():
            return _rejected(
                "group_mapped", result.message, RetryAdvice.AFTER_CORRECTION
            )
        case GroupDeletionCheckUnavailable():
            return _rejected(
                "group_deletion_check_unavailable",
                result.message,
                RetryAdvice.INSPECT_BEFORE_RETRY,
            )
    assert_never(result)


class AdministratorGroupOperations:
    def __init__(
        self,
        access: AdministratorAccess,
        groups: GroupManagementService,
    ) -> None:
        self._access = access
        self._groups = groups

    async def create(
        self, principal: AdministratorPrincipal, command: RegisterGroupMetadata
    ) -> Group:
        self._access.require(principal)
        result = await self._groups.create_group(command)
        if isinstance(result, GroupAlreadyExists):
            raise _rejected(
                "group_already_exists",
                "That exact group ID already exists. List groups and review it before granting access.",
                RetryAdvice.AFTER_CORRECTION,
            )
        return result

    async def update(
        self,
        principal: AdministratorPrincipal,
        group_id: str,
        command: UpdateGroupMetadata,
    ) -> Group:
        self._access.require(principal)
        result = await self._groups.update_group_metadata(group_id, command)
        if not isinstance(result, Group):
            raise group_rejection(result)
        return result
