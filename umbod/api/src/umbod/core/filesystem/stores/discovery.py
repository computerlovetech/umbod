from umbod.core.persistence import AllFields, Database, NoFilter, Query, Unordered

from ..authorization.discovery import AuthorizationNode, EffectivePermissionEvaluator, FilesystemAuthorizationSnapshot, mark_boundaries
from ..models import NodeId, RootParent
from ..namespaces.models import NamespacePolicy
from .authorization_facts import read_scoped_acls
from .namespaces import namespace_policies
from .schema import NODE_TABLE


def _namespace_lineage(
    nodes: tuple[AuthorizationNode, ...], policies: tuple[NamespacePolicy, ...],
) -> set[NodeId]:
    parents = {node.node_id: node.parent_id for node in nodes}
    lineage: set[NodeId] = set()
    for policy in policies:
        current = policy.root_node_id
        while current in parents and current not in lineage:
            lineage.add(current)
            parent = parents[current]
            if isinstance(parent, RootParent):
                break
            current = parent
    return lineage


class DatabaseFilesystemAuthorizationReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read(self) -> FilesystemAuthorizationSnapshot:
        async with self._database.read_session() as session:
            records = await session.find_many(
                NODE_TABLE,
                Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered()),
            )
            nodes = tuple(
                AuthorizationNode(node_id=row.payload.id, kind=row.payload.kind, parent_id=row.payload.parent_id)
                for row in records
            )
            policies = tuple(await namespace_policies(session))
            evaluator = EffectivePermissionEvaluator(frozenset(), nodes, (), (), policies)
            managed_descendants = tuple(
                node.node_id for node in nodes
                if (policy := evaluator.namespace(node.node_id)) is not None and node.node_id != policy.root_node_id
            )
            marker_only = _namespace_lineage(nodes, policies).difference(managed_descendants)
            owners, grants, independent_ids = await read_scoped_acls(
                session, managed_descendants, marker_only=tuple(marker_only),
            )
            return FilesystemAuthorizationSnapshot(
                nodes=mark_boundaries(nodes, independent_ids), namespaces=policies, ownerships=owners, grants=grants,
            )
