from collections.abc import Iterable
from enum import StrEnum
from typing import Self, Union

from pydantic import ConfigDict, Field, model_validator

from umbod.proxies import Model

from ..models import AccessGrant, DirectoryInheritance, NodeId, NodeKind, Ownership, Permission, Principal, RootParent
from ..namespace import ROOT_ID
from ..namespaces.models import NamespacePolicy
from .models import ResolvedIdentity


FILESYSTEM_DISCOVERY_CHANGED = "filesystem.discovery_changed"


class FilesystemOperation(StrEnum):
    HOME = "home"
    INSPECT = "inspect"
    LIST = "list"
    CREATE = "create"
    REPLACE_CONTENT = "replace_content"
    UPDATE_METADATA = "update_metadata"
    READ = "read"
    DELETE = "delete"
    SHARE = "share"


class AuthorizationNode(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: NodeId
    kind: NodeKind
    parent_id: Union[NodeId, RootParent]
    inheritance: DirectoryInheritance = DirectoryInheritance.INHERIT


def mark_boundaries(
    nodes: Iterable[AuthorizationNode], independent_ids: frozenset[NodeId],
) -> tuple[AuthorizationNode, ...]:
    return tuple(
        node.model_copy(update={"inheritance": DirectoryInheritance.INDEPENDENT})
        if node.node_id in independent_ids else node
        for node in nodes
    )


class AuthorizationGrant(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: NodeId
    principal: Principal
    permissions: frozenset[Permission]
    recursive: bool = Field(strict=True)


class FilesystemAuthorizationSnapshot(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    nodes: tuple[AuthorizationNode, ...]
    ownerships: tuple[Ownership, ...]
    grants: tuple[AuthorizationGrant, ...]
    namespaces: tuple[NamespacePolicy, ...]

    @model_validator(mode="after")
    def validate_unique_nodes(self) -> Self:
        if len({node.node_id for node in self.nodes}) != len(self.nodes):
            raise ValueError("Duplicate authorization node")
        if len({owner.node_id for owner in self.ownerships}) != len(self.ownerships):
            raise ValueError("Duplicate authorization owner")
        return self


class EffectivePermissionEvaluator:
    def __init__(
        self, principals: frozenset[Principal] | ResolvedIdentity, nodes: Iterable[AuthorizationNode],
        ownerships: Iterable[Ownership], grants: Iterable[AccessGrant | AuthorizationGrant],
        namespaces: Iterable[NamespacePolicy],
    ) -> None:
        self._identity = principals
        if isinstance(principals, ResolvedIdentity):
            principals = principals.principals
        self._principals = principals
        policies = tuple(namespaces)
        self._namespaces = {policy.root_node_id: policy for policy in policies}
        if len(self._namespaces) != len(policies):
            raise ValueError("Duplicate namespace roots")
        ancestry = tuple(nodes)
        self._nodes = {node.node_id: node for node in ancestry}
        if len(self._nodes) != len(ancestry):
            raise ValueError("Duplicate authorization node")
        self._owners = {owner.node_id: owner.owner for owner in ownerships}
        self._direct: dict[NodeId, frozenset[Permission]] = {}
        self._recursive: dict[NodeId, frozenset[Permission]] = {}
        for grant in grants:
            if grant.principal not in principals or (isinstance(grant, AccessGrant) and not grant.supported):
                continue
            permissions = frozenset(grant.permissions)
            self._direct[grant.node_id] = self._direct.get(grant.node_id, frozenset()) | permissions
            if grant.recursive is True:
                self._recursive[grant.node_id] = self._recursive.get(grant.node_id, frozenset()) | permissions
        self._inherited: dict[NodeId, frozenset[Permission]] = {}
        self._managed_by: dict[NodeId, NamespacePolicy] = {}
        self._zones: dict[NodeId, NodeId] = {}
        self._valid: set[NodeId] = set()
        self._invalid: set[NodeId] = set()

    def _resolve_lineage(self, node_id: NodeId) -> bool:
        visited: dict[NodeId, AuthorizationNode] = {}
        current_id = node_id
        while current_id not in self._valid:
            if current_id in visited or current_id in self._invalid or current_id not in self._nodes:
                self._invalid.update(visited)
                return False
            current = self._nodes[current_id]
            visited[current_id] = current
            if current.kind not in (NodeKind.DIRECTORY, NodeKind.FILE):
                self._invalid.update(visited)
                return False
            if isinstance(current.parent_id, RootParent):
                if current_id != ROOT_ID or current.kind != NodeKind.DIRECTORY:
                    self._invalid.update(visited)
                    return False
                break
            parent = self._nodes.get(current.parent_id)
            if parent is None or parent.kind != NodeKind.DIRECTORY:
                self._invalid.update(visited)
                return False
            current_id = parent.node_id
        for current in reversed(visited.values()):
            if not self._register_node(current):
                self._invalid.add(current.node_id)
                return False
            self._valid.add(current.node_id)
        return True

    def _register_node(self, node: AuthorizationNode) -> bool:
        policy = self._namespaces.get(node.node_id)
        if policy is not None:
            if node.kind != NodeKind.DIRECTORY or node.inheritance is not DirectoryInheritance.INHERIT:
                return False
        elif not isinstance(node.parent_id, RootParent):
            policy = self._managed_by.get(node.parent_id)
        if node.inheritance is DirectoryInheritance.INDEPENDENT:
            if policy is None or policy.kind != "shared" or node.kind != NodeKind.DIRECTORY:
                return False
        elif node.inheritance is not DirectoryInheritance.INHERIT:
            return False
        if policy is not None:
            self._managed_by[node.node_id] = policy
            if node.node_id == policy.root_node_id or node.inheritance is DirectoryInheritance.INDEPENDENT:
                self._zones[node.node_id] = node.node_id
            elif not isinstance(node.parent_id, RootParent):
                self._zones[node.node_id] = self._zones[node.parent_id]
        return True

    def namespace(self, node_id: NodeId) -> NamespacePolicy | None:
        if node_id == ROOT_ID or not self._resolve_lineage(node_id):
            return None
        return self._managed_by.get(node_id)

    def zone(self, node_id: NodeId, policy: NamespacePolicy) -> NodeId:
        if self.namespace(node_id) != policy:
            raise ValueError("Invalid authorization lineage")
        return self._zones[node_id]

    def permissions(self, node_id: NodeId) -> frozenset[Permission]:
        policy = self.namespace(node_id)
        if policy is None:
            return frozenset()
        baseline = (
            self._identity.namespace_permissions(policy)
            if isinstance(self._identity, ResolvedIdentity) else policy.permissions(self._principals)
        )
        return self.effective_permissions(node_id, policy, baseline, self._principals)

    def effective_permissions(
        self, node_id: NodeId, policy: NamespacePolicy, baseline: frozenset[Permission],
        owner_principals: frozenset[Principal],
    ) -> frozenset[Permission]:
        zone = self.zone(node_id, policy)
        if node_id == policy.root_node_id:
            return baseline
        if self._owners.get(node_id) in owner_principals or policy.owners.intersection(owner_principals):
            return frozenset(Permission)
        if zone != policy.root_node_id:
            baseline = frozenset()
        return baseline | self._direct.get(node_id, frozenset()) | self._ancestor_permissions(node_id, policy.root_node_id)

    def _ancestor_permissions(
        self, node_id: NodeId, namespace_root: NodeId,
    ) -> frozenset[Permission]:
        path: list[NodeId] = []
        current_id = node_id
        while current_id != namespace_root and current_id not in self._inherited:
            path.append(current_id)
            parent = self._nodes[current_id].parent_id
            if isinstance(parent, RootParent):
                return frozenset()
            current_id = parent
        inherited = self._inherited.get(current_id, frozenset())
        if current_id != namespace_root and self._nodes[current_id].kind == NodeKind.DIRECTORY:
            inherited |= self._recursive.get(current_id, frozenset())
        for current_id in reversed(path):
            current = self._nodes[current_id]
            if current.inheritance == DirectoryInheritance.INDEPENDENT:
                inherited = frozenset()
            self._inherited[current_id] = inherited
            if current.kind == NodeKind.DIRECTORY:
                inherited |= self._recursive.get(current_id, frozenset())
        return self._inherited[node_id]


def permitted_operations(
    snapshot: FilesystemAuthorizationSnapshot, identity: ResolvedIdentity
) -> frozenset[FilesystemOperation]:
    evaluator = EffectivePermissionEvaluator(identity, snapshot.nodes, snapshot.ownerships, snapshot.grants, snapshot.namespaces)
    operations: set[FilesystemOperation] = {FilesystemOperation.HOME}
    for node in snapshot.nodes:
        permissions = evaluator.permissions(node.node_id)
        if Permission.DISCOVER not in permissions:
            continue
        operations.add(FilesystemOperation.INSPECT)
        if Permission.SHARE in permissions:
            operations.add(FilesystemOperation.SHARE)
        if Permission.WRITE in permissions:
            operations.add(FilesystemOperation.UPDATE_METADATA)
        if node.kind == NodeKind.DIRECTORY:
            operations.add(FilesystemOperation.LIST)
            if Permission.WRITE in permissions:
                operations.add(FilesystemOperation.CREATE)
        if node.kind == NodeKind.FILE:
            if Permission.WRITE in permissions:
                operations.add(FilesystemOperation.REPLACE_CONTENT)
            if Permission.READ in permissions:
                operations.add(FilesystemOperation.READ)
            if Permission.DELETE in permissions:
                operations.add(FilesystemOperation.DELETE)
    return frozenset(operations)
