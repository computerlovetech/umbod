from dataclasses import dataclass

from umbod.core.persistence import ReadSession

from ..authorization.discovery import (
    AuthorizationNode, EffectivePermissionEvaluator, FilesystemAuthorizationSnapshot, mark_boundaries,
)
from ..errors import MissingNode
from ..authorization.models import ResolvedIdentity
from ..models import RootParent
from ..namespaces.models import NamespacePolicy
from ..ports import NodeReader
from ..stores.authorization_facts import read_scoped_acls


@dataclass(frozen=True)
class RemovalLineage:
    session: ReadSession
    nodes: NodeReader

    async def snapshot(
        self, child: AuthorizationNode, policy: NamespacePolicy, *, surviving: bool,
    ) -> FilesystemAuthorizationSnapshot:
        lineage = [child]
        visited = {child.node_id}
        parent_id = child.parent_id
        while not isinstance(parent_id, RootParent):
            if parent_id in visited:
                raise MissingNode(str(parent_id))
            parent = await self.nodes.get_node(parent_id)
            if parent.id != parent_id:
                raise MissingNode(str(parent_id))
            visited.add(parent_id)
            lineage.append(AuthorizationNode(node_id=parent.id, kind=parent.kind, parent_id=parent.parent_id))
            parent_id = parent.parent_id
        ids = tuple(node.node_id for node in lineage if not surviving or node.node_id != child.node_id)
        owners, grants, boundaries = await read_scoped_acls(self.session, ids, marker_only=())
        return FilesystemAuthorizationSnapshot(
            nodes=mark_boundaries(lineage, boundaries),
            ownerships=tuple(owner for owner in owners if owner.node_id == child.node_id),
            grants=tuple(grant for grant in grants if grant.recursive or grant.node_id == child.node_id),
            namespaces=(policy,),
        )


def removal_access(
    snapshot: FilesystemAuthorizationSnapshot, identity: ResolvedIdentity,
) -> EffectivePermissionEvaluator:
    return EffectivePermissionEvaluator(
        identity, snapshot.nodes, snapshot.ownerships, snapshot.grants, snapshot.namespaces,
    )
