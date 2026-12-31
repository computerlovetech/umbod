from itertools import batched

from umbod.core.persistence import OneOf, Query, ReadSession, Unordered

from ..authorization.discovery import AuthorizationNode, EffectivePermissionEvaluator, mark_boundaries
from ..authorization.managed import FilesystemIdentity, ManagedNamespaceIdentity
from ..authorization.service import NodeAuthority, managed_visible_nodes
from ..errors import InvalidMove
from ..models import Node, NodeId, NodeKind, Permission, Principal, RootParent
from ..ports import SessionAccess
from ..transactions import FilesystemSession


async def recursive_rights(
    session: FilesystemSession, parent: Node, authority: NodeAuthority,
) -> set[tuple[Principal, Permission]]:
    rights: set[tuple[Principal, Permission]] = set()
    visited: set[NodeId] = set()
    while parent.id != authority.policy.root_node_id:
        if parent.id in visited or parent.kind != NodeKind.DIRECTORY:
            raise InvalidMove()
        visited.add(parent.id)
        for grant in await session.access_control.list_grants(parent.id):
            if grant.supported and grant.recursive:
                rights.update((grant.principal, bit) for bit in grant.permissions)
        if parent.id == authority.zone:
            break
        if isinstance(parent.parent_id, RootParent):
            raise InvalidMove()
        parent = await session.namespace.get_node(parent.parent_id)
    return rights


async def _child_ids(session: ReadSession, parents: set[NodeId]) -> tuple[NodeId, ...]:
    from ..stores.schema import NODE_KEY_PROJECTION, NODE_PARENT, NODE_TABLE

    ids: list[NodeId] = []
    for batch in batched(sorted(map(str, parents)), 200):
        children = await session.find_many(
            NODE_TABLE, Query(OneOf(NODE_PARENT, batch), NODE_KEY_PROJECTION, Unordered()),
        )
        ids.extend(NodeId(child.node_id) for child in children)
    return tuple(ids)


async def _writable_children(
    access: SessionAccess, identity: FilesystemIdentity, ids: tuple[NodeId, ...], zone: NodeId,
) -> list[Node]:
    from ..stores.authorization_facts import read_lineages, read_scoped_acls

    if isinstance(identity, ManagedNamespaceIdentity):
        return [
            child.node for child in await managed_visible_nodes(identity, ids)
            if child.authority.zone == zone and Permission.WRITE in child.authority.permissions
        ]
    session = access.authorization_session
    nodes = await read_lineages(session, ids)
    policies = await access.list_namespace_policies()
    roots = {policy.root_node_id for policy in policies}
    ordinary = tuple(key for key in nodes if key not in roots and not isinstance(nodes[key].parent_id, RootParent))
    owners, grants, boundaries = await read_scoped_acls(session, ordinary, marker_only=tuple(nodes))
    ancestry = mark_boundaries((
        AuthorizationNode(node_id=node.id, kind=node.kind, parent_id=node.parent_id) for node in nodes.values()
    ), boundaries)
    evaluator = EffectivePermissionEvaluator(identity, ancestry, owners, grants, policies)
    return [
        nodes[key] for key in ids
        if (policy := evaluator.namespace(key)) is not None and evaluator.zone(key, policy) == zone
        and {Permission.DISCOVER, Permission.WRITE} <= evaluator.permissions(key)
    ]


async def require_writable_tree(
    session: FilesystemSession, identity: FilesystemIdentity, root: NodeId, zone: NodeId,
) -> None:
    access = session.access_control
    if not isinstance(access, SessionAccess):
        raise InvalidMove()
    pending = {root}
    visited: set[NodeId] = set()
    while pending:
        visited.update(pending)
        ids = await _child_ids(access.authorization_session, pending)
        if not ids:
            return
        children = await _writable_children(access, identity, ids, zone)
        if len(children) != len(ids) or any(
            child.id in visited or child.parent_id not in pending for child in children
        ):
            raise InvalidMove()
        pending = {child.id for child in children if child.kind == NodeKind.DIRECTORY}
