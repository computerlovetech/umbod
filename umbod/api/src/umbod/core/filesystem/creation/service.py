from umbod.core.callers import CallerSnapshot

from ..authorization import (
    FilesystemIdentityResolver,
    PermissionDenied,
    UnresolvedIdentity,
)
from ..authorization.service import resolved_access
from ..sharing.errors import InvalidSharingPolicy
from ..browsing import NodeSummary, summary
from ..errors import StorageFailure
from ..models import DirectoryInheritance, NodeId, NodeKind, NodeMetadata, NoOwnership, Ownership, Permission
from ..transactions import FilesystemSession, FilesystemTransactions


async def require_unowned_unshared_node(session: FilesystemSession, node_id: NodeId) -> None:
    ownership = await session.access_control.find_owner(node_id)
    if (
        not isinstance(ownership, NoOwnership)
        or await session.access_control.list_grants(node_id)
        or await session.access_control.get_inheritance(node_id) != DirectoryInheritance.INHERIT
    ):
        raise StorageFailure("New node has pre-existing policies")


class CreationService:
    def __init__(
        self, resolver: FilesystemIdentityResolver, transactions: FilesystemTransactions
    ) -> None:
        self._resolver = resolver
        self._transactions = transactions

    async def create_file(
        self, snapshot: CallerSnapshot, parent_id: NodeId, name: str, metadata: NodeMetadata
    ) -> NodeSummary:
        return await self._create(snapshot, parent_id, name, NodeKind.FILE, metadata, DirectoryInheritance.INHERIT)

    async def create_directory(
        self, snapshot: CallerSnapshot, parent_id: NodeId, name: str, metadata: NodeMetadata
    ) -> NodeSummary:
        return await self.create_directory_with_inheritance(
            snapshot, parent_id, name, metadata, DirectoryInheritance.INHERIT,
        )

    async def create_directory_with_inheritance(
        self, snapshot: CallerSnapshot, parent_id: NodeId, name: str, metadata: NodeMetadata,
        inheritance: DirectoryInheritance,
    ) -> NodeSummary:
        if not isinstance(inheritance, DirectoryInheritance):
            raise InvalidSharingPolicy()
        return await self._create(snapshot, parent_id, name, NodeKind.DIRECTORY, metadata, inheritance)

    async def _create(
        self, snapshot: CallerSnapshot, parent_id: NodeId, name: str,
        kind: NodeKind, metadata: NodeMetadata, inheritance: DirectoryInheritance,
    ) -> NodeSummary:
        identity = await self._resolver.resolve(snapshot)
        if isinstance(identity, UnresolvedIdentity):
            raise PermissionDenied("Unresolved filesystem identity")
        async with self._transactions.transaction() as session:
            policy, permissions = await resolved_access(
                identity, parent_id, session.namespace, session.access_control,
            )
            if policy is None or not {Permission.DISCOVER, Permission.WRITE}.issubset(permissions):
                raise PermissionDenied()
            if inheritance == DirectoryInheritance.INDEPENDENT and policy.kind != "shared":
                raise InvalidSharingPolicy()
            node = await session.namespace.create_node(parent_id, name, kind, metadata)
            await require_unowned_unshared_node(session, node.id)
            await session.access_control.set_owner(Ownership(node_id=node.id, owner=identity.user))
            if inheritance == DirectoryInheritance.INDEPENDENT:
                await session.access_control.set_inheritance(node.id, inheritance)
            result = summary(node)
        return result
