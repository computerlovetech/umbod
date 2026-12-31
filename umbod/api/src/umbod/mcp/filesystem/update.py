from typing import Any
from uuid import UUID

from fastmcp.tools.base import Tool, ToolResult
from mcp.types import ToolAnnotations
from pydantic import Field, PrivateAttr

from umbod.core.filesystem.updates import NodeChanges

from .argument_errors import argument_json
from umbod.mcp.responses.progress import operation_completed

from .errors import filesystem_operation
from .nodes.links import file_link_result
from .nodes.models import FilesystemNodeSummary
from .ports import FilesystemCallerCapture, FilesystemServiceFactory
from .nodes.enrichment import enrich_nodes


class UpdateNodeCommand(NodeChanges):
    node_id: UUID
    expected_revision: int = Field(ge=1, le=9_999_999_999_999_999_999, strict=True)


class FilesystemUpdateNodeTool(Tool):
    _callers: FilesystemCallerCapture = PrivateAttr()
    _services: FilesystemServiceFactory = PrivateAttr()

    def __init__(self, callers: FilesystemCallerCapture, services: FilesystemServiceFactory) -> None:
        super().__init__(
            name="update_filesystem_node",
            description=(
                "Atomically update a file or directory name, parent or metadata with its current revision. "
                "Provide at least one of name, parent_id or metadata; empty updates are invalid. "
                "Omitted fields and bytes are preserved. Requires discover and write on the item; "
                "renaming also requires discover and write on the parent. Moves require discover and write on both parents and the entire subtree. "
                "Moves must stay within the same namespace and permission boundary. Independent directories and their ancestors cannot be moved. Direct grants are preserved. "
                "Moves cannot change inherited recursive folder access. "
                "Namespace root metadata may change, but roots cannot be renamed or moved. "
                "An empty attributes.description clears the description. Returns file resource links when discover access remains. "
                "view_url opens the authenticated Umbod browser view, not a public share, download, or MCP resource read; null when discovery is lost. "
                "Permissions and visibility are rechecked after the update; later policy changes require fresh inspection. "
                "If access is revoked (can_discover=false), a completed update may return an error instead of node details. "
                "Inspect the current state before retrying."
            ),
            parameters=UpdateNodeCommand.model_json_schema(),
            output_schema=FilesystemNodeSummary.model_json_schema(),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False,
            ),
        )
        self._callers = callers
        self._services = services

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        command = UpdateNodeCommand.model_validate_json(argument_json(arguments, allow_nan=True))
        with filesystem_operation():
            caller = self._callers.capture()
            node = await self._services.updates().update_node(
                caller, command.node_id, command.to_core_patch(), expected_revision=command.expected_revision,
            )
            operation_completed()
            [result] = await enrich_nodes(self._services, caller, [node])
            return file_link_result(
                result, [result] if result.permissions.can_discover else [], result.model_dump_json(), self._services.read_max_bytes(),
            )
