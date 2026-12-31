from typing import Any
from uuid import UUID

from fastmcp.tools.base import Tool, ToolResult
from mcp.types import ToolAnnotations
from pydantic import ConfigDict, Field, PrivateAttr

from umbod.core.filesystem.content.errors import UploadTooLarge
from umbod.mcp.responses.progress import operation_completed
from umbod.proxies import Model

from .errors import ReplacementTooLarge, filesystem_operation
from .inline_content import InlineContent, content_stream, decoded_content
from .nodes.enrichment import current_projection
from .nodes.links import file_link_result, project_view_node
from .nodes.models import FilesystemViewNodeSummary
from .ports import FilesystemCallerCapture, FilesystemServiceFactory


class ReplaceContentCommand(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: UUID = Field(description="UUID of the existing file to replace.")
    expected_revision: int = Field(
        strict=True, ge=1, le=9_999_999_999_999_999_999,
        description="Revision of the file version this replacement is based on.",
    )
    content: InlineContent


class FilesystemReplaceContentTool(Tool):
    _callers: FilesystemCallerCapture = PrivateAttr()
    _services: FilesystemServiceFactory = PrivateAttr()

    def __init__(self, callers: FilesystemCallerCapture, services: FilesystemServiceFactory) -> None:
        super().__init__(
            name="filesystem_replace_content",
            description=(
                "Replace the complete contents of the existing file identified by node_id, preserving its identity and sharing. "
                "Requires discover and write on that file. Supply expected_revision for the version being replaced. "
                "For read-modify-write use the revision captured by resources/read. If your client hides that revision, "
                "get the revision with filesystem_browse stat BEFORE reading, then use that earlier revision. "
                "On a stale revision reread the file and review its changes before preparing a new replacement. "
                "Supply content as UTF-8 text or canonical padded base64 data. Empty content empties the file. "
                "Maximum 10485760 decoded bytes (10 MiB); lower server limits apply. "
                "Returns updated file metadata, revision and a resource link."
            ),
            parameters=ReplaceContentCommand.model_json_schema(),
            output_schema=FilesystemViewNodeSummary.model_json_schema(),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False,
            ),
        )
        self._callers = callers
        self._services = services

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            command = ReplaceContentCommand.model_validate(arguments)
            data = decoded_content(command.content, self.name)
        except UploadTooLarge:
            with filesystem_operation():
                raise ReplacementTooLarge() from None
        with filesystem_operation():
            caller = self._callers.capture()
            try:
                node = await self._services.content().replace_content(
                    caller, command.node_id, content_stream(data), expected_revision=command.expected_revision,
                )
            except UploadTooLarge:
                raise ReplacementTooLarge() from None
            operation_completed()
            [node] = await current_projection(self._services, caller, [node])
            result = project_view_node(node, self._services.view_url)
            return file_link_result(result, [result], result.model_dump_json(), self._services.read_max_bytes())
