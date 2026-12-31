from ..authorization import FilesystemIdentityResolver, PermissionDenied
from ..authorization.managed import FilesystemCaller, FilesystemIdentity
from ..authorization.service import NodeAuthority, resolved_authority
from ..access import CallerNodeSummary
from ..access.service import project_mutation_result_access
from ..browsing.service import summary
from ..errors import InvalidMove, RootMutation, WrongNodeKind
from ..models import Node, NodeId, NodeKind, NodeMetadata, NodeUpdate, Permission, RootParent, UnchangedContentType
from ..transactions import FilesystemSession, FilesystemTransactions, WriteTransactions
from .models import NodePatch, Unchanged
from .placement import recursive_rights, require_writable_tree


class NodeUpdateService:
    def __init__(
        self, resolver: FilesystemIdentityResolver, transactions: FilesystemTransactions,
    ) -> None:
        self._transactions = WriteTransactions(transactions.transaction, resolver)

    async def _require_write(
        self, session: FilesystemSession, identity: FilesystemIdentity, node_id: NodeId,
    ) -> NodeAuthority:
        authority = await resolved_authority(identity, node_id, session.namespace, session.access_control)
        if authority is None or not {Permission.DISCOVER, Permission.WRITE}.issubset(authority.permissions):
            raise PermissionDenied()
        return authority

    async def check_update_eligibility(self, snapshot: FilesystemCaller, node_id: NodeId) -> None:
        async with self._transactions.authorized(snapshot) as (session, identity):
            await self._require_write(session, identity, node_id)

    async def _require_placement(
        self, session: FilesystemSession, identity: FilesystemIdentity,
        authority: NodeAuthority, node: Node, patch: NodePatch,
    ) -> None:
        if isinstance(patch.name, Unchanged) and isinstance(patch.parent_id, Unchanged):
            return
        if isinstance(node.parent_id, RootParent) or node.id == authority.policy.root_node_id:
            raise RootMutation()
        source_access = await self._require_write(session, identity, node.parent_id)
        if isinstance(patch.parent_id, Unchanged) or patch.parent_id == node.parent_id:
            return
        destination_access = await self._require_write(session, identity, patch.parent_id)
        source = await session.namespace.get_node(node.parent_id)
        target = await session.namespace.get_node(patch.parent_id)
        if source.kind != NodeKind.DIRECTORY or target.kind != NodeKind.DIRECTORY:
            raise WrongNodeKind()
        if not (
            authority.zone == source_access.zone == destination_access.zone
            and authority.policy.id == source_access.policy.id == destination_access.policy.id
        ):
            raise InvalidMove()
        if await recursive_rights(session, source, source_access) != await recursive_rights(
            session, target, destination_access,
        ):
            raise InvalidMove()
        if node.kind == NodeKind.DIRECTORY:
            await require_writable_tree(session, identity, node.id, authority.zone)

    def _metadata(self, node: Node, patch: NodePatch) -> NodeMetadata:
        if isinstance(patch.metadata, Unchanged):
            return node.metadata
        attributes = {**node.metadata.attributes, **patch.metadata.attributes}
        if patch.metadata.attributes.get("description") == "":
            attributes.pop("description")
        content_type = (
            node.metadata.content_type
            if isinstance(patch.metadata.content_type, UnchangedContentType) else patch.metadata.content_type
        )
        return NodeMetadata(attributes=attributes, content_type=content_type)

    async def update_node(
        self, snapshot: FilesystemCaller, node_id: NodeId, patch: NodePatch, *, expected_revision: int,
    ) -> CallerNodeSummary:
        async with self._transactions.authorized(snapshot) as (session, identity):
            authority = await self._require_write(session, identity, node_id)
            node = await session.namespace.get_node(node_id)
            await self._require_placement(session, identity, authority, node, patch)
            details = NodeUpdate(
                name=node.name if isinstance(patch.name, Unchanged) else patch.name,
                parent_id=node.parent_id if isinstance(patch.parent_id, Unchanged) else patch.parent_id,
                metadata=self._metadata(node, patch),
            )
            updated = await session.namespace.update_details(
                node_id, details=details, expected_revision=expected_revision,
            )
            return await project_mutation_result_access(session, identity, summary(updated))
