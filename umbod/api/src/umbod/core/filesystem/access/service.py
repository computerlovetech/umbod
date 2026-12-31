from collections.abc import Sequence

from ..authorization import FilesystemIdentityResolver, PermissionDenied, ResolvedIdentity
from ..authorization.managed import (
    FilesystemCaller, FilesystemIdentity, ManagedNamespaceIdentity,
    authorized_identity, namespace_permissions,
)
from ..authorization.service import (
    ManagedNodeAccess, allows_resolved, managed_node_access, managed_share_anchors, resolved_access,
)
from ..browsing import NodeSummary
from ..browsing.service import managed_summary, summary
from ..errors import MissingNode
from ..models import NodeId, NodeKind, Ownership, Permission, RootParent
from ..namespaces.models import NamespacePolicy
from ..transactions import FilesystemReadSession, FilesystemSession, FilesystemTransactions
from .models import CallerNodeSummary, CallerPermissions, NamespaceVisibility, RestrictedVisibility, Visibility


async def project_mutation_result_access(
    session: FilesystemSession | FilesystemReadSession, identity: FilesystemIdentity, node: NodeSummary,
) -> CallerNodeSummary:
    if isinstance(identity, ManagedNamespaceIdentity):
        if identity.reader is not session.access_control:
            raise PermissionDenied()
        [access] = await managed_node_access(identity, (node.id,))
        return _project_managed(identity, access)
    return await _project_user(session, identity, node.id)


async def _project_user(
    session: FilesystemSession | FilesystemReadSession, identity: ResolvedIdentity, node_id: NodeId,
) -> CallerNodeSummary:
    try:
        current = await session.namespace.get_node(node_id)
    except MissingNode:
        raise PermissionDenied() from None
    policy, permissions = await resolved_access(identity, node_id, session.namespace, session.access_control)
    node = summary(current)
    if policy is None:
        return _project_access(node.model_copy(update={"parent_id": RootParent()}), RestrictedVisibility(type="restricted"), permissions)
    if policy.root_node_id == node.id:
        node = node.model_copy(update={"parent_id": RootParent()})
    else:
        node = await _redact_parent(session, identity, node)
    return _project_access(node, _visibility(identity, policy, permissions), permissions)


def _project_managed(identity: ManagedNamespaceIdentity, access: ManagedNodeAccess) -> CallerNodeSummary:
    authority = access.authority
    visibility = _visibility(identity, authority.policy, authority.permissions)
    return _project_access(managed_summary(access), visibility, authority.permissions)


def _visibility(identity: FilesystemIdentity, policy: NamespacePolicy, permissions: frozenset[Permission]) -> Visibility:
    if Permission.DISCOVER not in permissions or Permission.DISCOVER not in namespace_permissions(identity, policy):
        return RestrictedVisibility(type="restricted")
    return NamespaceVisibility(type="namespace", namespace_id=policy.id, kind=policy.kind, name=policy.name)


def _project_access(
    node: NodeSummary, visibility: Visibility, permissions: frozenset[Permission],
) -> CallerNodeSummary:
    return CallerNodeSummary(
        **node.model_dump(exclude={"permissions", "visible_to"}),
        permissions=CallerPermissions(
            can_discover=Permission.DISCOVER in permissions,
            can_read=Permission.READ in permissions,
            can_write=Permission.WRITE in permissions,
            can_share=Permission.SHARE in permissions,
            can_delete=node.kind == NodeKind.FILE and Permission.DELETE in permissions,
        ),
        visible_to=visibility,
    )


async def _is_user_owned(session: FilesystemReadSession, identity: ResolvedIdentity, node_id: NodeId) -> bool:
    ownership = await session.access_control.find_owner(node_id)
    return isinstance(ownership, Ownership) and ownership.owner == identity.user


async def _redact_parent(
    session: FilesystemReadSession | FilesystemSession, identity: FilesystemIdentity, node: NodeSummary,
) -> NodeSummary:
    parent_id = node.parent_id
    if isinstance(parent_id, RootParent) or await allows_resolved(
        identity, parent_id, Permission.DISCOVER, session.namespace, session.access_control,
    ):
        return node
    return node.model_copy(update={"parent_id": RootParent()})


class AccessMetadataService:
    def __init__(self, resolver: FilesystemIdentityResolver, transactions: FilesystemTransactions) -> None:
        self._resolver = resolver
        self._transactions = transactions

    async def list_shared_with_me(self, caller: FilesystemCaller) -> list[CallerNodeSummary]:
        async with (
            self._transactions.read() as session,
            authorized_identity(self._resolver, caller, session.access_control) as identity,
        ):
            if isinstance(identity, ManagedNamespaceIdentity):
                nodes = [_project_managed(identity, item) for item in await managed_share_anchors(identity)]
            else:
                nodes = await self._user_anchors(session, identity)
            return sorted(nodes, key=lambda node: (node.name, node.id))

    async def _user_anchors(
        self, session: FilesystemReadSession, identity: ResolvedIdentity,
    ) -> list[CallerNodeSummary]:
        candidates = await session.access_control.list_granted_node_ids(identity.principals)
        nodes: list[CallerNodeSummary] = []
        for node_id in candidates:
            policy, permissions = await resolved_access(identity, node_id, session.namespace, session.access_control)
            if policy is None or node_id == policy.root_node_id or Permission.DISCOVER not in permissions:
                continue
            if await _is_user_owned(session, identity, node_id):
                continue
            node = await session.namespace.get_node(node_id)
            node_summary = await _redact_parent(session, identity, summary(node))
            nodes.append(_project_access(node_summary, _visibility(identity, policy, permissions), permissions))
        return nodes

    async def enrich_nodes(
        self, caller: FilesystemCaller, nodes: Sequence[NodeSummary],
    ) -> list[CallerNodeSummary]:
        return await self.nodes_by_id(caller, tuple(NodeSummary.model_validate(node).id for node in nodes))

    async def nodes_by_id(
        self, caller: FilesystemCaller, ids: tuple[NodeId, ...],
    ) -> list[CallerNodeSummary]:
        async with (
            self._transactions.read() as session,
            authorized_identity(self._resolver, caller, session.access_control) as identity,
        ):
            if isinstance(identity, ManagedNamespaceIdentity):
                return [_project_managed(identity, item) for item in await managed_node_access(identity, ids)]
            nodes = [await _project_user(session, identity, node_id) for node_id in ids]
            if any(not node.permissions.can_discover for node in nodes):
                raise PermissionDenied()
            return nodes
