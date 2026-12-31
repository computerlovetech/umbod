import json
from collections.abc import Callable

from fastmcp.server.dependencies import get_access_token
from fastmcp.tools import InputRequiredToolResult

from umbod.core.filesystem.authorization.managed import FilesystemCaller, ManagedFilesystemCaller
from umbod.core.filesystem.browsing import NodeSummary
from umbod.core.invocation import ApprovalNonceStore
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.elicitation import ConfirmationUnavailable, McpConfirmation
from umbod.mcp.elicitation.protocol import ConfirmationCall

from .approval_state import FILE_DELETION_CONFIRMATION, FileDeletionApprovalUnavailable, approval_caller
from .models import DeleteFileCommand, FileDeletionConfirmation
from .ports import FileDeletionApproval, FileDeletionApprovalPolicy


class McpFilesystemDeletionApproval:
    def __init__(
        self,
        nonce_store: ApprovalNonceStore,
        clock: Callable[[], float],
        random_token: Callable[[], str],
        *, policy: FileDeletionApprovalPolicy,
    ) -> None:
        self._confirmation = McpConfirmation(nonce_store, clock, random_token)
        self._policy = policy

    async def confirm(
        self, caller: FilesystemCaller, command: DeleteFileCommand, node: NodeSummary,
    ) -> FileDeletionApproval | InputRequiredToolResult:
        try:
            call = ConfirmationCall.current()
            token = get_access_token()
            client_id = token.client_id if token else ""
            if isinstance(caller, ManagedFilesystemCaller) and not client_id:
                return FileDeletionApproval.DENIED
            result = await self._confirm(caller, command, node, call, client_id)
            if result is not FileDeletionApproval.APPROVED:
                return result
            if await self._policy.read_mcp_filesystem_enabled() is not True:
                return FileDeletionApproval.DENIED
            current = get_access_token()
            if (
                (current.client_id if current else "") != client_id
                or current_request_connector_scope()
                or ConfirmationCall.current() != call
            ):
                return FileDeletionApproval.DENIED
            return result
        except ConfirmationUnavailable:
            raise FileDeletionApprovalUnavailable() from None

    async def _confirm(
        self, caller: FilesystemCaller, command: DeleteFileCommand, node: NodeSummary,
        call: ConfirmationCall, client_id: str,
    ) -> FileDeletionApproval | InputRequiredToolResult:
        if (
            call.is_direct(FILE_DELETION_CONFIRMATION)
            and not call.is_continuation()
            and await self._policy.requires_mcp_file_deletion_approval() is False
        ):
            return FileDeletionApproval.APPROVED
        result = await self._confirmation.confirm_call(
            approval_caller(caller), command, operation=FILE_DELETION_CONFIRMATION,
            prompt=self._message(command, node), call=call, client_id=client_id,
            response_type=FileDeletionConfirmation,
        )
        if isinstance(result, InputRequiredToolResult):
            return result
        return FileDeletionApproval(result.value)

    @staticmethod
    def _message(command: DeleteFileCommand, node: NodeSummary) -> str:
        return (
            f"Permanently delete file {json.dumps(node.name, ensure_ascii=True)} "
            f"(UUID {command.node_id}, expected_revision {command.expected_revision})? "
            "This permanently removes its namespace entry, ownership, and grants. "
            "There is no trash or restore. Stored bytes are not erased."
        )
