from umbod.core.callers import CallerSnapshot

from ..authorization import PermissionDenied
from ..authorization.managed import FilesystemCaller, FilesystemIdentity
from ..authorization.service import resolved_permissions
from ..browsing import NodeSummary, summary
from ..creation.service import require_unowned_unshared_node
from ..models import ContentRef, Node, NodeId, NodeKind, NodeMetadata, Ownership, Permission
from ..namespace import require_directory
from ..transactions import FilesystemSession


def require_human(snapshot: FilesystemCaller) -> None:
    if not isinstance(snapshot, CallerSnapshot):
        raise PermissionDenied()


async def require_access(
    session: FilesystemSession, identity: FilesystemIdentity, node_id: NodeId, permission: Permission,
) -> None:
    permissions = await resolved_permissions(identity, node_id, session.namespace, session.access_control)
    if not {Permission.DISCOVER, permission} <= permissions:
        raise PermissionDenied()


async def require_destination(
    session: FilesystemSession, identity: FilesystemIdentity, parent_id: NodeId,
) -> Node:
    await require_access(session, identity, parent_id, Permission.WRITE)
    return require_directory(await session.namespace.get_node(parent_id))


async def publish_file(
    session: FilesystemSession, identity: FilesystemIdentity, parent_id: NodeId,
    name: str, metadata: NodeMetadata, content: ContentRef,
) -> NodeSummary:
    node = await session.namespace.create_node(parent_id, name, NodeKind.FILE, metadata)
    await require_unowned_unshared_node(session, node.id)
    await session.access_control.set_owner(Ownership(node_id=node.id, owner=identity.actor))
    updated = await session.namespace.update_node(node.id, content=content, expected_revision=node.revision)
    return summary(updated)
