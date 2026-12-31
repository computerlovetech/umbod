from typing import Any

from fastmcp.tools.base import Tool, ToolResult
from mcp.types import ToolAnnotations
from pydantic import PrivateAttr

from umbod.core.filesystem.content.errors import UploadTooLarge
from umbod.mcp.responses.progress import operation_completed

from ..errors import filesystem_operation
from ..inline_content import content_stream, decoded_content
from ..nodes.enrichment import current_projection
from ..nodes.links import file_link_result, project_view_node
from ..nodes.models import FilesystemViewNodeSummary
from ..ports import FilesystemCallerCapture, FilesystemServiceFactory
from .one_shot_models import UploadCommand


class FilesystemUploadTool(Tool):
    _callers: FilesystemCallerCapture = PrivateAttr()
    _services: FilesystemServiceFactory = PrivateAttr()

    def __init__(self, callers: FilesystemCallerCapture, services: FilesystemServiceFactory) -> None:
        super().__init__(
            name="filesystem_upload",
            description=(
                "Create a file in the selected namespace with UTF-8 text or canonical padded base64 content. "
                "Access follows the parent directory; do not assume privacy. "
                "Maximum 10485760 decoded bytes (10 MiB); lower server limits apply. "
                "One-shot upload, without chunking or resumability. Retrying is not idempotent. "
                "Returns file metadata and an MCP resource link, never uploaded content. "
                "view_url opens the authenticated Umbod browser view, not a public share, download, or MCP resource read. "
                f"Use resources/read for current content up to {services.read_max_bytes()} bytes; larger files require an HTTP download."
            ),
            parameters=UploadCommand.model_json_schema(),
            output_schema=FilesystemViewNodeSummary.model_json_schema(),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False,
            ),
        )
        self._callers = callers
        self._services = services

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            command = UploadCommand.model_validate(arguments)
            content = decoded_content(command.content, self.name)
        except UploadTooLarge:
            with filesystem_operation():
                raise
        with filesystem_operation():
            caller = self._callers.capture()
            uploads = self._services.uploads()
            session = await uploads.begin(
                caller, command.parent_id, command.name, command.metadata, len(content),
            )
            content_type = command.metadata.content_type
            await uploads.put(
                caller, session.id,
                content_type if isinstance(content_type, str) else "application/octet-stream",
                content_stream(content),
            )
            result = await uploads.complete_verified(caller, session.id)
            operation_completed()
            [projected] = await current_projection(self._services, caller, [result.node])
            node = project_view_node(projected, self._services.view_url)
            return file_link_result(node, [node], "File uploaded successfully.\n" + node.model_dump_json(), self._services.read_max_bytes())
