from typing import Any

from fastmcp.tools import InputRequiredToolResult
from fastmcp.tools.base import Tool, ToolResult
from mcp.types import ToolAnnotations
from pydantic import PrivateAttr

from umbod.core.filesystem.authorization.managed import FilesystemCaller, ManagedFilesystemCaller
from umbod.core.filesystem.errors import RevisionConflict

from ..argument_errors import argument_json
from umbod.mcp.responses.progress import operation_completed, operation_started

from ..errors import filesystem_delete_approval_denied, filesystem_preflight
from .models import DeleteFileCommand, FileDeletionResult
from .ports import FileDeletionApproval, FilesystemDeletionApproval
from ..ports import FilesystemCallerCapture, FilesystemServiceFactory


def _same_caller(original: FilesystemCaller, current: FilesystemCaller) -> bool:
    if isinstance(original, ManagedFilesystemCaller) or isinstance(current, ManagedFilesystemCaller):
        return (
            isinstance(original, ManagedFilesystemCaller) and isinstance(current, ManagedFilesystemCaller)
            and original.registry is current.registry and original == current
        )
    return original.caller == current.caller


class FilesystemDeleteFileTool(Tool):
    _callers: FilesystemCallerCapture = PrivateAttr()
    _services: FilesystemServiceFactory = PrivateAttr()
    _approval: FilesystemDeletionApproval = PrivateAttr()

    def __init__(
        self, callers: FilesystemCallerCapture, services: FilesystemServiceFactory,
        approval: FilesystemDeletionApproval,
    ) -> None:
        super().__init__(
            name="filesystem_delete_file",
            description=(
                "Permanently remove one file's namespace entry, ownership and direct grants. "
                "Requires its UUID and current revision from filesystem browsing. "
                "By default it also requires explicit human confirmation; the instance may disable the prompt for new direct calls. "
                "Any pending approval must still be completed explicitly. Stale revisions fail. "
                "Directories, the root and recursive deletion are unsupported. "
                "Does not erase stored bytes or provide trash or restore. "
                "Retrying a successful deletion fails because the file no longer exists."
            ),
            parameters=DeleteFileCommand.model_json_schema(),
            output_schema=FileDeletionResult.model_json_schema(),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False,
            ),
        )
        self._callers = callers
        self._services = services
        self._approval = approval

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        command = DeleteFileCommand.model_validate_json(argument_json(arguments, allow_nan=False))
        with filesystem_preflight():
            caller = self._callers.capture()
            deletion = self._services.deletion()
            await deletion.check_delete_eligibility(caller, command.node_id)
            node = await self._services.browsing().get_node(caller, command.node_id)
            if node.revision != command.expected_revision:
                raise RevisionConflict(str(command.node_id))
            approval = await self._approval.confirm(caller, command, node)
            if isinstance(approval, InputRequiredToolResult):
                return approval
            if approval is not FileDeletionApproval.APPROVED:
                raise filesystem_delete_approval_denied()
            current_caller = self._callers.capture()
            if not _same_caller(caller, current_caller):
                raise filesystem_delete_approval_denied()
            operation_started()
            await deletion.delete_file(
                current_caller, command.node_id, expected_revision=command.expected_revision,
            )
            operation_completed()
            result = FileDeletionResult(node_id=command.node_id, deleted=True)
            return ToolResult(
                content="File deleted successfully.",
                structured_content=result.model_dump(mode="json"),
            )
