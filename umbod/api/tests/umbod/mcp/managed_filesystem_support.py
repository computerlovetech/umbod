from typing import Any

from fastmcp import Client
from mcp_types import ResourceLink

from tests.umbod.mcp.agent_session_support import AGENT_ADMIN, AGENT_ISSUER, AgentApplication
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceAccessChange, SharedNamespaceView
from umbod.core.filesystem.target_grants import (
    FilesystemGrantManagementService, FilesystemGrantSnapshot, NamespaceAssignment,
)
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry
from umbod.infrastructure import create_filesystem_namespace_management


FILE_TOOLS = {
    "filesystem_browse", "get_filesystem_node", "list_filesystem_children",
    "create_filesystem_directory", "create_filesystem_file", "filesystem_upload",
    "filesystem_replace_content", "update_filesystem_node",
    "filesystem_begin_upload", "filesystem_complete_upload", "filesystem_delete_file",
    "filesystem_search_sharing_recipients", "filesystem_share",
}
FILE_TEMPLATE = "umbod://filesystem/files/{node_id}"
METADATA = {"content_type": "text/plain", "attributes": {}}


async def shared_namespace(host: AgentApplication, *groups: NamespaceAccessChange) -> SharedNamespaceView:
    service = create_filesystem_namespace_management(database=host.database, issuer=AGENT_ISSUER)
    result = await service.create(CreateSharedNamespace(name="Research", access_changes=list(groups)))
    assert isinstance(result, SharedNamespaceView)
    return result


async def configure_files(
    host: AgentApplication, target: GrantTarget, *direct: NamespaceAssignment, enabled: bool,
    registry: GrantTargetRegistry = DEFAULT_TARGET_REGISTRY,
) -> FilesystemGrantSnapshot:
    grants = FilesystemGrantManagementService(
        host.database, AdministratorAccess("administrators"), AGENT_ISSUER, registry=registry,
    )
    state = await grants.read(AGENT_ADMIN, target)
    return await grants.replace(
        AGENT_ADMIN, target, expected_etag=state.etag,
        enabled=enabled, node_shares_enabled=state.node_shares_enabled, direct=direct,
    )


async def upload(client: Client, parent_id: str) -> tuple[dict[str, Any], str]:
    result = await client.call_tool("filesystem_upload", {
        "parent_id": parent_id, "name": "report.txt", "metadata": METADATA,
        "content": {"encoding": "utf-8", "text": "first draft"},
    })
    node = result.structured_content
    assert node is not None
    assert node["permissions"] == {
        "can_discover": True, "can_read": True, "can_write": True, "can_delete": True, "can_share": True,
    }
    assert node["view_url"].endswith(f'/files?node={node["id"]}')
    assert not {"download", "transfer", "upload_id", "session_secret"} & node.keys()
    link, = [item for item in result.content if isinstance(item, ResourceLink)]
    assert str(link.uri) == FILE_TEMPLATE.format(node_id=node["id"])
    return node, str(link.uri)
