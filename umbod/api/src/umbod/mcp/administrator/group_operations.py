import json
from typing import assert_never

from mcp.types import InputRequiredResult
from pydantic import ConfigDict

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.groups.models import (
    Group,
    GroupAlreadyExists,
    GroupDeleted,
    GroupDeletionCheckUnavailable,
    GroupDeletionRejection,
    GroupInstance,
    GroupInUse,
    GroupMapped,
    GroupNotFound,
    GroupRevision,
    GroupRevisionConflict,
    PreparedGroupDeletion,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
)
from umbod.core.groups.service import GroupManagementService
from umbod.core.responses import RetryAdvice
from umbod.mcp.elicitation import ConfirmationOperation, McpConfirmation
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected

from .confirmation import CONFIRMATION_UNAVAILABLE_WITH_UI, AdministratorConfirmation


_DELETE_CONFIRMATION = ConfirmationOperation(
    tool_name="admin_apply",
    purpose="admin_delete_group:v1",
    request_key="admin_delete_group_approval",
    nonce_prefix="admin-delete-group",
)


class GroupDeletionBinding(GroupInstance):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    expected_revision: GroupRevision


def _rejected(code: str, message: str, retry: RetryAdvice) -> BuiltinToolRejected:
    operation_rejected_before_work()
    return operation_rejected(code, message, retry)


def _group_rejection(result: GroupDeletionRejection) -> BuiltinToolRejected:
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


def _prompt(target: PreparedGroupDeletion) -> str:
    group = target.group
    return (
        f"Permanently delete Umbod group {json.dumps(group.label, ensure_ascii=True)} "
        f"(ID {json.dumps(group.group_id, ensure_ascii=True)}, revision {group.revision})? "
        "This removes the group from Umbod. It does not delete a group at the identity provider."
    )


class AdministratorGroupOperations:
    def __init__(
        self,
        access: AdministratorAccess,
        groups: GroupManagementService,
        confirmation: McpConfirmation,
        membership_claim: str,
    ) -> None:
        self._access = access
        self._groups = groups
        self._confirmation = AdministratorConfirmation(access, confirmation, membership_claim)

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
            raise _group_rejection(result)
        return result

    async def delete(
        self,
        principal: AdministratorPrincipal,
        group_id: str,
        expected_revision: GroupRevision,
    ) -> GroupDeleted | InputRequiredResult:
        self._access.require(principal)
        operation_rejected_before_work()
        target = await self._groups.prepare_delete_group(group_id, expected_revision)
        if not isinstance(target, PreparedGroupDeletion):
            raise _group_rejection(target)
        binding = GroupDeletionBinding(
            group_id=group_id,
            instance_id=target.instance_id,
            expected_revision=expected_revision,
        )
        decision = await self._confirmation.require(
            principal, binding, operation=_DELETE_CONFIRMATION, prompt=_prompt(target),
            error_prefix="group_deletion",
            denial="Group deletion requires fresh, explicit human confirmation. The group was not deleted.",
            unavailable=CONFIRMATION_UNAVAILABLE_WITH_UI,
        )
        if isinstance(decision, InputRequiredResult):
            return decision
        result = await self._groups.delete_prepared_group(target)
        if not isinstance(result, GroupDeleted):
            raise _group_rejection(result)
        return result
