from dataclasses import dataclass

from umbod.core.callers import CallerSnapshot

from ..errors import MissingNode, PolicyDecodingFailure
from ..models import AccessGrant, DirectoryInheritance, NodeId, Ownership, Permission, RootParent
from ..ports import AccessControlReader, NodeReader
from ..namespaces.models import NamespacePolicy
from .discovery import AuthorizationNode, EffectivePermissionEvaluator, mark_boundaries
from .errors import PermissionDenied
from .models import AuthorizationDecision, ResolvedIdentity, UnresolvedIdentity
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

    async def _allows(
        self, caller: CallerSnapshot, node_id: NodeId, permission: Permission
    ) -> bool:
        identity = await self._resolver.resolve(caller)
        if isinstance(identity, UnresolvedIdentity):
            return False
        return await allows_resolved(identity, node_id, permission, self._namespace, self._access_control)

    async def require(
        self, caller: CallerSnapshot, node_id: NodeId, permission: Permission
    ) -> None:
        decision = await self.decide(caller, node_id, permission)
        if not decision.allowed:
            raise PermissionDenied(f"{permission.value} denied for node {node_id}")


async def allows_resolved(
    identity: ResolvedIdentity,
    node_id: NodeId,
    permission: Permission,
    namespace: NodeReader,
    access_control: AccessControlReader,
) -> bool:
    return permission in await resolved_permissions(identity, node_id, namespace, access_control)


async def resolved_permissions(
    identity: ResolvedIdentity,
    node_id: NodeId,
    namespace: NodeReader,
    access_control: AccessControlReader,
) -> frozenset[Permission]:
    _, permissions = await resolved_access(identity, node_id, namespace, access_control)
    return permissions


async def resolved_access(
    identity: ResolvedIdentity, node_id: NodeId, namespace: NodeReader,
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


async def resolved_authority(
    identity: ResolvedIdentity, node_id: NodeId, namespace: NodeReader,
    access_control: AccessControlReader,
) -> NodeAuthority | None:
    try:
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
            return NodeAuthority(policy, policy.permissions(identity.principals), node_id)
        if policy.kind == "personal" and policy.owners.intersection(identity.principals):
            return NodeAuthority(policy, frozenset(Permission), policy.root_node_id)
        owner = await access_control.find_owner(node_id)
        owners = (owner,) if isinstance(owner, Ownership) else ()
        grants: list[AccessGrant] = []
        for node in nodes:
            if node.node_id == policy.root_node_id:
                break
            grants.extend(await access_control.list_grants(node.node_id))
        evaluator = EffectivePermissionEvaluator(identity.principals, marked, owners, grants, policies)
        return NodeAuthority(policy, evaluator.permissions(node_id), evaluator.zone(node_id, policy))
    except (MissingNode, PolicyDecodingFailure):
        return None
