from copy import deepcopy
from functools import cache
from typing import Annotated, Any
from uuid import UUID

from fastmcp.tools import FunctionTool
from fastmcp.tools.base import ToolResult
from mcp.types import ToolAnnotations
from pydantic import Field

from umbod.core.filesystem.models import DirectoryInheritance, InputName, NodeKind
from umbod.core.tool_exposure import BuiltinProvider
from umbod.mcp.tools import McpObservedToolRegistrar
from umbod.mcp.tools.registration import tool_result_is_error
from umbod.proxies import Model

from .argument_errors import FilesystemArgumentErrorsTool
from .discovery.authorization import FilesystemToolVisibility
from .browsing.tool import FilesystemBrowseTool
from .deletion.tool import FilesystemDeleteFileTool
from umbod.mcp.responses.progress import operation_completed

from .errors import filesystem_operation
from .nodes.links import file_link_result
from .nodes.models import FilesystemChildren, FilesystemCreatedDirectory, FilesystemDownload, FilesystemGetNode, FilesystemNodeMetadata, FilesystemNodeSummary
from .ports import FilesystemCallerCapture, FilesystemServiceFactory
from .deletion.ports import FilesystemDeletionApproval
from .nodes.enrichment import enrich_children, enrich_nodes
from .sharing.tools import FilesystemSearchSharingRecipientsTool, FilesystemShareTool
from .replace_content import FilesystemReplaceContentTool
from .update import FilesystemUpdateNodeTool
from .uploads.one_shot import FilesystemUploadTool
from .uploads.sessions import FilesystemBeginUploadTool, FilesystemCompleteUploadTool, validated_api_origin


@cache
def _node_output_schema_template(model: type[Model]) -> dict[str, Any]:
    return model.model_json_schema()


def register_filesystem_tools(
    registrar: McpObservedToolRegistrar,
    callers: FilesystemCallerCapture,
    services: FilesystemServiceFactory,
    visibility: FilesystemToolVisibility,
    deletion_approval: FilesystemDeletionApproval,
) -> None:
    registrar = registrar.for_provider(BuiltinProvider.FILESYSTEM)
    for tool, operation_names in (
        (FilesystemBrowseTool(callers, services), frozenset({"ls", "tree", "stat", "home", "namespaces", "shared_with_me"})),
        (FilesystemUploadTool(callers, services), frozenset()),
        (FilesystemBeginUploadTool(callers, services), frozenset()),
        (FilesystemCompleteUploadTool(callers, services), frozenset()),
        (FilesystemReplaceContentTool(callers, services), frozenset()),
        (FilesystemUpdateNodeTool(callers, services), frozenset()),
        (FilesystemDeleteFileTool(callers, services, deletion_approval), frozenset()),
        (FilesystemSearchSharingRecipientsTool(callers, services), frozenset()),
        (FilesystemShareTool(callers, services), frozenset()),
    ):
        tool.auth = visibility.authorize
        registered = registrar.register_tool(
            FilesystemArgumentErrorsTool(tool), result_is_error=tool_result_is_error,
            operation_names=operation_names, builtin_response=True,
        )
        visibility.register_tool(registered)

    async def get_filesystem_node(node_id: UUID) -> ToolResult:
        with filesystem_operation():
            snapshot = callers.capture()
            node = await services.browsing().get_node(snapshot, node_id)
            operation_completed()
            result = (await enrich_nodes(services, snapshot, [node]))[0]
            if result.kind == NodeKind.FILE and result.permissions.can_discover and result.permissions.can_read:
                origin = validated_api_origin(services.transfer_api_origin())
                grant = services.download_issuer().issue(snapshot, result.id, result.revision)
                result = FilesystemGetNode(
                    **result.model_dump(),
                    download=FilesystemDownload(
                        url=f"{origin}/api/filesystem/downloads/{result.id}/transfer?token={grant.token}",
                        expires_at=grant.expires_at,
                    ),
                )
            return file_link_result(result, [result], result.model_dump_json(), services.read_max_bytes())

    async def list_filesystem_children(parent_id: UUID) -> ToolResult:
        with filesystem_operation():
            snapshot = callers.capture()
            nodes = await services.browsing().list_children(snapshot, parent_id)
            operation_completed()
            result = FilesystemChildren(nodes=await enrich_children(services, snapshot, parent_id, nodes))
            return file_link_result(result, result.nodes, result.model_dump_json(), services.read_max_bytes())

    async def create_filesystem_file(
        parent_id: UUID, name: InputName, metadata: FilesystemNodeMetadata
    ) -> ToolResult:
        with filesystem_operation():
            snapshot = callers.capture()
            node = await services.creation().create_file(snapshot, parent_id, name, metadata)
            operation_completed()
            result = (await enrich_nodes(services, snapshot, [node]))[0]
            return file_link_result(result, [result], result.model_dump_json(), services.read_max_bytes())

    async def create_filesystem_directory(
        parent_id: UUID, name: InputName, metadata: FilesystemNodeMetadata,
        inheritance: Annotated[DirectoryInheritance, Field(
            default=DirectoryInheritance.INHERIT,
            description="Inherit parent permissions or start an independent directory in a shared namespace.",
        )],
    ) -> FilesystemCreatedDirectory:
        with filesystem_operation():
            snapshot = callers.capture()
            node = await services.creation().create_directory_with_inheritance(
                snapshot, parent_id, name, metadata, inheritance,
            )
            operation_completed()
            summary = (await enrich_nodes(services, snapshot, [node]))[0]
            return FilesystemCreatedDirectory(**summary.model_dump(), inheritance=inheritance)

    for function, description, readonly, output_model in (
        (
            get_filesystem_node,
            "Get a filesystem node by UUID with an MCP resource link for files. Readable files include a sensitive "
            "download.url for raw bytes, including files above the resource read limit. Anyone with the URL can "
            "GET it repeatedly without credentials until download.expires_at (five minutes) while access and revision remain current. Never send cookies or "
            "Authorization headers or follow redirects. Call get_filesystem_node again to renew.",
            True, FilesystemGetNode,
        ),
        (list_filesystem_children, "List discoverable children with MCP resource links for files.", True, FilesystemChildren),
        (create_filesystem_file, "Create an empty file in the selected namespace and return its MCP resource link. Access follows the parent directory; do not assume privacy.", False, FilesystemNodeSummary),
        (
            create_filesystem_directory,
            "Create an empty directory. Omit inheritance or use 'inherit' to follow parent permissions. "
            "In shared namespaces only, 'independent' stops namespace and ancestor permissions at this directory. "
            "The creator owns it and can share it explicitly.",
            False, FilesystemCreatedDirectory,
        ),
    ):
        tool = FunctionTool.from_function(
            function, name=function.__name__, description=description + " view_url opens the authenticated Umbod browser view, not a public share, download, or MCP resource read.",
            auth=visibility.authorize, tags=set(), meta={},
        )
        tool.output_schema = deepcopy(_node_output_schema_template(output_model))
        tool.annotations = ToolAnnotations(
            readOnlyHint=readonly,
            destructiveHint=False,
            idempotentHint=readonly,
            openWorldHint=False,
        )
        registered = registrar.register_tool(
            FilesystemArgumentErrorsTool(tool), result_is_error=tool_result_is_error,
            operation_names=frozenset(), builtin_response=True,
        )
        visibility.register_tool(registered)
