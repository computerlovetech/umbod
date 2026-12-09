import json
from collections.abc import Callable

from fastmcp.server.dependencies import get_access_token
from fastmcp.tools import InputRequiredToolResult

from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem.browsing import NodeSummary
from umbod.core.invocation import ApprovalNonceStore
from umbod.mcp.elicitation import ConfirmationUnavailable, McpConfirmation
from umbod.mcp.elicitation.protocol import ConfirmationCall

from .approval_state import FILE_DELETION_CONFIRMATION, FileDeletionApprovalUnavailable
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
        self, caller: CallerSnapshot, command: DeleteFileCommand, node: NodeSummary,
    ) -> FileDeletionApproval | InputRequiredToolResult:
        try:
            return await self._confirm(caller, command, node)
        except ConfirmationUnavailable:
            raise FileDeletionApprovalUnavailable() from None

    async def _confirm(
        self, caller: CallerSnapshot, command: DeleteFileCommand, node: NodeSummary,
    ) -> FileDeletionApproval | InputRequiredToolResult:
        call = ConfirmationCall.current()
        if (
            call.is_direct(FILE_DELETION_CONFIRMATION)
            and not call.is_continuation()
            and await self._policy.requires_mcp_file_deletion_approval() is False
        ):
            return FileDeletionApproval.APPROVED
        token = get_access_token()
        result = await self._confirmation.confirm_call(
            caller, command, operation=FILE_DELETION_CONFIRMATION, prompt=self._message(command, node),
            call=call, client_id=token.client_id if token else "", response_type=FileDeletionConfirmation,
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
