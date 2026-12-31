from pydantic import ValidationError

from umbod.core.persistence import (
    AllFields,
    Database,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    Unordered,
)

from ..authorization import ResolvedIdentity
from ..authorization.discovery import AuthorizationNode, EffectivePermissionEvaluator, mark_boundaries
from ..browsing.exploration.models import BrowseScope
from ..browsing.service import discover_denied
from ..errors import StorageFailure
from ..models import Node, NodeId, NodeKind, Permission, RootParent
from .authorization_facts import read_scoped_acls
from .namespaces import namespace_policies
from .schema import NODE_ID, NODE_PARENT, NODE_TABLE


class _DiscoveryDenied:
    pass


class DatabaseBrowseScopeReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read_scope(self, node_id: NodeId, identity: ResolvedIdentity) -> tuple[BrowseScope, ResolvedIdentity]:
        try:
            async with self._database.read_session() as session:
                identity = await identity.in_session(session)
                outcome = await _read_browse_scope(session, node_id, identity)
        except (
            PersistenceBusyError,
            PersistenceDecodingError,
            PersistenceOperationError,
            ValidationError,
        ) as error:
            raise StorageFailure("Filesystem exploration read failed") from error
        if isinstance(outcome, _DiscoveryDenied):
            raise discover_denied(node_id)
        return outcome, identity


async def _read_lineage(session: ReadSession, node_id: NodeId) -> dict[NodeId, Node]:
    nodes: dict[NodeId, Node] = {}
    while node_id not in nodes:
        record = await session.find_one(
            NODE_TABLE, Query(filter=Equals(NODE_ID, str(node_id)), projection=AllFields(), ordering=Unordered()),
        )
        if record is None or record.payload.id != node_id:
            return {}
        nodes[node_id] = record.payload
        if isinstance(record.payload.parent_id, RootParent):
            return nodes
        node_id = record.payload.parent_id
    return {}


async def _read_browse_scope(
    session: ReadSession, node_id: NodeId, identity: ResolvedIdentity,
) -> BrowseScope | _DiscoveryDenied:
    nodes = await _read_lineage(session, node_id)
    if not nodes:
        return _DiscoveryDenied()
    try:
        policies = tuple(await namespace_policies(session))
    except ValueError as error:
        raise StorageFailure("Filesystem exploration read failed") from error
    ancestry = tuple(
        AuthorizationNode(node_id=node.id, kind=node.kind, parent_id=node.parent_id)
        for node in nodes.values()
    )
    evaluator = EffectivePermissionEvaluator(identity.principals, ancestry, (), (), policies)
    policy = evaluator.namespace(node_id)
    if policy is None:
        return _DiscoveryDenied()
    lineage = tuple(nodes)
    scoped_ids = lineage[:lineage.index(policy.root_node_id)]
    ownerships, grants, independent_ids = await read_scoped_acls(session, scoped_ids, marker_only=lineage[len(scoped_ids):])
    evaluator = EffectivePermissionEvaluator(
        identity, mark_boundaries(ancestry, independent_ids), ownerships, grants, policies,
    )
    if Permission.DISCOVER not in evaluator.permissions(node_id):
        return _DiscoveryDenied()
    scope = BrowseScope(
        nodes=tuple(nodes.values()), ownerships=ownerships, grants=grants,
        namespaces=policies, independent_ids=independent_ids,
    )
    return await _include_children(session, nodes[node_id], scope)


async def _include_children(session: ReadSession, target: Node, scope: BrowseScope) -> BrowseScope:
    if target.kind != NodeKind.DIRECTORY:
        return scope
    children = await session.find_many(
        NODE_TABLE, Query(filter=Equals(NODE_PARENT, str(target.id)), projection=AllFields(), ordering=Unordered()),
    )
    roots = {policy.root_node_id for policy in scope.namespaces}
    ids = tuple(record.payload.id for record in children if record.payload.id not in roots)
    child_roots = tuple(record.payload.id for record in children if record.payload.id in roots)
    owners, grants, boundaries = await read_scoped_acls(session, ids, marker_only=child_roots)
    return BrowseScope(
        nodes=scope.nodes + tuple(record.payload for record in children),
        ownerships=scope.ownerships + owners, grants=scope.grants + grants,
        namespaces=scope.namespaces, independent_ids=scope.independent_ids | boundaries,
    )
