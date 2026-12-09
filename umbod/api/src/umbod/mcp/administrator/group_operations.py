import json
from typing import assert_never

from fastmcp.server.dependencies import get_server
from fastmcp.tools import InputRequiredToolResult
from mcp.types import InputRequiredResult
from pydantic import ConfigDict

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.callers import CallerSnapshot, GroupMembership, SubjectIdentity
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
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.mcp.auth.caller import get_caller_context
from umbod.mcp.elicitation import (
    ConfirmationDecision,
    ConfirmationOperation,
    ConfirmationUnavailable,
    McpConfirmation,
)
from umbod.mcp.responses.progress import (
    operation_rejected_before_work,
    operation_started,
)
from umbod.mcp.tools.errors import BuiltinToolRejected

from .principal import current_administrator_principal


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
    return BuiltinToolRejected(
        message,
        details=ToolErrorDetails(code=code, message=message, issues=()),
        retry=retry,
    )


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


def _approval_denied() -> BuiltinToolRejected:
    return _rejected(
        "group_deletion_approval_denied",
        "Group deletion requires fresh, explicit human confirmation. The group was not deleted.",
        RetryAdvice.NEVER,
    )


def _approval_unavailable() -> BuiltinToolRejected:
    return _rejected(
        "group_deletion_approval_unavailable",
        "Human confirmation is unavailable for this call. Use a client with MCP elicitation or the admin UI.",
        RetryAdvice.NEVER,
    )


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
        self._confirmation = confirmation
        self._membership_claim = membership_claim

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
        caller = self._caller(principal)
        target = await self._groups.prepare_delete_group(group_id, expected_revision)
        if not isinstance(target, PreparedGroupDeletion):
            raise _group_rejection(target)
        binding = GroupDeletionBinding(
            group_id=group_id,
            instance_id=target.instance_id,
            expected_revision=expected_revision,
        )
        try:
            decision = await self._confirmation.confirm(
                caller, binding, operation=_DELETE_CONFIRMATION, prompt=_prompt(target)
            )
        except ConfirmationUnavailable:
            raise _approval_unavailable() from None
        if isinstance(decision, InputRequiredToolResult):
            return decision.input_required
        if decision is not ConfirmationDecision.APPROVED:
            raise _approval_denied()
        current_principal = current_administrator_principal(self._membership_claim)
        self._access.require(current_principal)
        if self._caller(current_principal).caller != caller.caller:
            raise _approval_denied()
        operation_started()
        result = await self._groups.delete_prepared_group(target)
        if not isinstance(result, GroupDeleted):
            raise _group_rejection(result)
        return result

    @staticmethod
    def _caller(principal: AdministratorPrincipal) -> CallerSnapshot:
        caller = get_caller_context(get_server())
        if (
            not isinstance(caller.subject, SubjectIdentity)
            or not caller.subject.subject.strip()
        ):
            raise _approval_unavailable()
        return CallerSnapshot(
            caller=caller, groups=GroupMembership(group_ids=principal.memberships)
        )
