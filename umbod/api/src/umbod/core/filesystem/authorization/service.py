from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal

from umbod.core.callers import CallerSnapshot
from umbod.core.persistence import PersistenceDecodingError

from ..errors import MissingNode, PolicyDecodingFailure
from ..models import AccessGrant, DirectoryInheritance, Node, NodeId, Ownership, Permission, RootParent
from ..namespace import ROOT_ID
from ..ports import AccessControlReader, AuthorizationReadSource, NodeReader
from ..namespaces.models import NamespacePolicy
from .discovery import AuthorizationNode, EffectivePermissionEvaluator, mark_boundaries
from .errors import PermissionDenied
from .managed import FilesystemIdentity, ManagedNamespaceIdentity, authorized_identity, namespace_permissions
from .models import AuthorizationDecision
from .ports import FilesystemIdentityResolver


class AuthorizationService:
    def __init__(
        self,
        resolver: FilesystemIdentityResolver,
        namespace: NodeReader,
        access_control: AccessControlReader,
    ) -> None:
        self._resolver = resolver
        self._namespace = namespace
        self._access_control = access_control

    async def decide(
        self, caller: CallerSnapshot, node_id: NodeId, permission: Permission
    ) -> AuthorizationDecision:
        allowed = await self._allows(caller, node_id, permission)
        return AuthorizationDecision(
            node_id=node_id, permission=permission, allowed=allowed
        )

    @asynccontextmanager
    async def _read(self) -> AsyncIterator[tuple[NodeReader, AccessControlReader]]:
        if isinstance(self._access_control, AuthorizationReadSource):
            async with self._access_control.authorization_read() as readers:
                yield readers
        else:
            yield self._namespace, self._access_control

    async def _allows(
        self, caller: CallerSnapshot, node_id: NodeId, permission: Permission
    ) -> bool:
        try:
            async with (
                self._read() as (namespace, access_control),
                authorized_identity(self._resolver, caller, access_control) as identity,
            ):
                return await allows_resolved(identity, node_id, permission, namespace, access_control)
        except PermissionDenied:
            return False

    async def require(
        self, caller: CallerSnapshot, node_id: NodeId, permission: Permission
    ) -> None:
        decision = await self.decide(caller, node_id, permission)
        if not decision.allowed:
            raise PermissionDenied(f"{permission.value} denied for node {node_id}")


async def allows_resolved(
    identity: FilesystemIdentity,
    node_id: NodeId,
    permission: Permission,
    namespace: NodeReader,
    access_control: AccessControlReader,
) -> bool:
    return permission in await resolved_permissions(identity, node_id, namespace, access_control)


async def resolved_permissions(
    identity: FilesystemIdentity,
    node_id: NodeId,
    namespace: NodeReader,
    access_control: AccessControlReader,
) -> frozenset[Permission]:
    _, permissions = await resolved_access(identity, node_id, namespace, access_control)
    return permissions


async def resolved_access(
    identity: FilesystemIdentity, node_id: NodeId, namespace: NodeReader,
    access_control: AccessControlReader,
) -> tuple[NamespacePolicy | None, frozenset[Permission]]:
    access = await resolved_authority(identity, node_id, namespace, access_control)
    if access is None:
        return None, frozenset()
    return access.policy, access.permissions


@dataclass(frozen=True, slots=True)
class NodeAuthority:
    policy: NamespacePolicy
    permissions: frozenset[Permission]
    zone: NodeId


async def _lineage(node_id: NodeId, namespace: NodeReader) -> list[AuthorizationNode]:
    nodes: list[AuthorizationNode] = []
    visited: set[NodeId] = set()
    while node_id not in visited:
        visited.add(node_id)
        node = await namespace.get_node(node_id)
        if node.id != node_id:
            return []
        nodes.append(AuthorizationNode(node_id=node.id, kind=node.kind, parent_id=node.parent_id))
        if isinstance(node.parent_id, RootParent):
            return nodes
        node_id = node.parent_id
    return []


async def _read_inheritance(
    nodes: list[AuthorizationNode], access_control: AccessControlReader,
) -> tuple[AuthorizationNode, ...]:
    independent_ids: set[NodeId] = set()
    for node in nodes:
        mode = await access_control.get_inheritance(node.node_id)
        if mode is DirectoryInheritance.INDEPENDENT:
            independent_ids.add(node.node_id)
        elif mode is not DirectoryInheritance.INHERIT:
            raise PolicyDecodingFailure("Invalid directory inheritance")
    return mark_boundaries(nodes, frozenset(independent_ids))


@dataclass(frozen=True, slots=True)
class ManagedNodeAccess:
    node: Node
    authority: NodeAuthority
    parent_visible: bool


@dataclass(frozen=True, slots=True)
class _ManagedBatch:
    identity: ManagedNamespaceIdentity
    requested: tuple[NodeId, ...]
    nodes: dict[NodeId, Node]
    evaluator: EffectivePermissionEvaluator

    def authority(self, node_id: NodeId) -> NodeAuthority | None:
        policy = self.evaluator.namespace(node_id)
        if policy is None or policy.issuer != self.identity.issuer:
            return None
        permissions = self.evaluator.effective_permissions(
            node_id, policy, namespace_permissions(self.identity, policy), frozenset({self.identity.actor}),
        )
        return NodeAuthority(policy, permissions, self.evaluator.zone(node_id, policy)) if permissions else None

    def visible(self) -> list[ManagedNodeAccess]:
        result: list[ManagedNodeAccess] = []
        for node_id in self.requested:
            authority = self.authority(node_id)
            if authority is None or Permission.DISCOVER not in authority.permissions:
                continue
            node = self.nodes[node_id]
            parent = None if isinstance(node.parent_id, RootParent) else self.authority(node.parent_id)
            result.append(ManagedNodeAccess(
                node, authority, parent is not None and Permission.DISCOVER in parent.permissions,
            ))
        return result


async def _managed_owners(
    identity: ManagedNamespaceIdentity, nodes: dict[NodeId, Node], scope: set[NodeId],
) -> tuple[Ownership, ...]:
    from ..stores.authorization_facts import read_owners

    actor = identity.actor
    homes = {policy.root_node_id for policy in identity.lineage_policies(nodes) if actor in policy.owners}
    owners = await read_owners(identity.reader.authorization_session, scope | homes)
    for root in homes:
        if nodes[root].parent_id != ROOT_ID or Ownership(node_id=root, owner=actor) not in owners:
            raise PermissionDenied()
    return owners


async def _managed_batch(
    identity: ManagedNamespaceIdentity, requested: tuple[NodeId, ...] | Literal["anchors"],
) -> _ManagedBatch:
    from ..stores.authorization_facts import read_lineages, read_principal_grants

    actor = identity.actor
    session = identity.reader.authorization_session
    try:
        if requested == "anchors":
            grants = await read_principal_grants(session, identity.principals, scope="anchors")
            node_ids = tuple(grant.node_id for grant in grants if identity.ordinary(grant.node_id))
        else:
            node_ids = requested
        nodes = await read_lineages(session, node_ids)
        scope = {node_id for node_id in nodes if identity.ordinary(node_id)}
        owners = await _managed_owners(identity, nodes, scope)
        if requested == "anchors":
            owned = {owner.node_id for owner in owners if owner.owner == actor}
            node_ids = tuple(set(node_ids) - owned)
        else:
            grants = await read_principal_grants(session, identity.principals, scope=scope)
        boundaries = await identity.reader.independent_ids(tuple(nodes))
    except (MissingNode, PolicyDecodingFailure, PersistenceDecodingError):
        raise PermissionDenied() from None
    identity.require_active()
    marked = mark_boundaries((
        AuthorizationNode(node_id=node.id, kind=node.kind, parent_id=node.parent_id)
        for node in nodes.values()
    ), boundaries)
    evaluator = EffectivePermissionEvaluator(identity.principals, marked, owners, grants, identity.lineage_policies(nodes))
    return _ManagedBatch(identity, node_ids, nodes, evaluator)


async def managed_visible_nodes(
    identity: ManagedNamespaceIdentity, node_ids: tuple[NodeId, ...],
) -> list[ManagedNodeAccess]:
    return (await _managed_batch(identity, node_ids)).visible()


async def managed_node_access(
    identity: ManagedNamespaceIdentity, node_ids: tuple[NodeId, ...],
) -> list[ManagedNodeAccess]:
    result = await managed_visible_nodes(identity, node_ids)
    if len(result) != len(node_ids):
        raise PermissionDenied()
    return result


async def managed_share_anchors(identity: ManagedNamespaceIdentity) -> list[ManagedNodeAccess]:
    identity.require_active()
    if not identity.principals:
        return []
    return (await _managed_batch(identity, "anchors")).visible()


async def resolved_authority(
    identity: FilesystemIdentity, node_id: NodeId, namespace: NodeReader,
    access_control: AccessControlReader,
) -> NodeAuthority | None:
    try:
        if isinstance(identity, ManagedNamespaceIdentity):
            if identity.reader is not access_control:
                raise PermissionDenied()
            if not identity.active:
                return None
            batch = await _managed_batch(identity, (node_id,))
            return batch.authority(node_id)
        policies = await access_control.list_namespace_policies()
        nodes = await _lineage(node_id, namespace)
        structural = EffectivePermissionEvaluator(identity.principals, nodes, (), (), policies)
        if structural.namespace(node_id) is None:
            return None
        marked = await _read_inheritance(nodes, access_control)
        evaluator = EffectivePermissionEvaluator(identity.principals, marked, (), (), policies)
        policy = evaluator.namespace(node_id)
        if policy is None:
            return None
        if policy.root_node_id == node_id:
            return NodeAuthority(policy, identity.namespace_permissions(policy), node_id)
        if policy.kind == "personal" and policy.owners.intersection(identity.principals):
            return NodeAuthority(policy, frozenset(Permission), policy.root_node_id)
        owner = await access_control.find_owner(node_id)
        owners = (owner,) if isinstance(owner, Ownership) else ()
        grants: list[AccessGrant] = []
        for node in nodes:
            if node.node_id == policy.root_node_id:
                break
            grants.extend(await access_control.list_grants(node.node_id))
        evaluator = EffectivePermissionEvaluator(identity, marked, owners, grants, policies)
        return NodeAuthority(policy, evaluator.permissions(node_id), evaluator.zone(node_id, policy))
    except (MissingNode, PolicyDecodingFailure):
        return None
