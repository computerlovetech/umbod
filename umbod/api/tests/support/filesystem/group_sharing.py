from asyncio import Lock
from uuid import UUID
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from umbod.core.group_grants.contracts import DirectoryEntry
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.filesystem.ports import NodeReader
from umbod.core.filesystem.sharing.errors import InvalidSharingPolicy
from umbod.core.groups.models import Group
from umbod.core.filesystem.models import DirectoryInheritance, NoOwnership
from umbod.core.filesystem.namespace import ROOT_ID, initial_root
from umbod.core.filesystem.namespaces import NamespacePolicy
from umbod.core.identity_directory.ports import ObservedUserDirectory
from tests.support.identity_directory import InMemoryIdentityDirectory
from umbod.core.filesystem import (
    AccessControlDriver, AccessGrant, ContentRef, MissingNode,
    Node, NodeId, NodeKind, NodeMetadata, Ownership, OwnershipNotFound, Principal,
)
from umbod.core.filesystem.sharing.ports import (
    ManagedDirectory, RegisteredGroupReader, SharingGrantWriter, SharingSession, SummarySession,
)


SHARING_NAMESPACE_ID = UUID("00000000-0000-0000-0000-000000000101")
SHARING_NODE_ID = UUID("00000000-0000-0000-0000-000000000102")


def sharing_node() -> Node:
    return initial_root().model_copy(update={"id": SHARING_NODE_ID, "parent_id": SHARING_NAMESPACE_ID, "name": "shared"})


def sharing_namespace_policy() -> NamespacePolicy:
    return NamespacePolicy(id=SHARING_NAMESPACE_ID, root_node_id=SHARING_NAMESPACE_ID, name="Namespace", kind="shared", issuer="issuer", revision=1, owners=frozenset(), grants=())


class SharingNamespace:
    def __init__(self, nodes: tuple[Node, ...]) -> None:
        root = initial_root()
        namespace = root.model_copy(update={"id": SHARING_NAMESPACE_ID, "parent_id": ROOT_ID, "name": "Namespace"})
        self.nodes = {node.id: node for node in (root, namespace, *nodes)}

    async def get_node(self, node_id: NodeId) -> Node:
        try:
            return self.nodes[node_id]
        except KeyError as error:
            raise MissingNode() from error

    async def get_root(self) -> Node:
        raise NotImplementedError()

    async def list_children(self, parent_id: NodeId) -> list[Node]:
        return [node for node in self.nodes.values() if node.parent_id == parent_id]

    async def create_node(
        self, parent_id: NodeId, name: str, kind: NodeKind, metadata: NodeMetadata,
    ) -> Node:
        raise NotImplementedError()

    async def update_node(
        self, node_id: NodeId, *, content: ContentRef, expected_revision: int,
    ) -> Node:
        raise NotImplementedError()

    async def delete_node(self, node_id: NodeId, *, expected_revision: int) -> None:
        raise NotImplementedError()


class SharingPolicies:
    def __init__(self, ownership: Ownership, grants: tuple[AccessGrant, ...]) -> None:
        self.owners = {ownership.node_id: ownership}
        self.inheritance: dict[NodeId, DirectoryInheritance] = {}
        self.grants = {(grant.node_id, grant.principal): grant for grant in grants}

    async def list_namespace_policies(self) -> list[NamespacePolicy]:
        return [sharing_namespace_policy()]

    async def get_inheritance(self, node_id: NodeId) -> DirectoryInheritance:
        return self.inheritance.get(node_id, DirectoryInheritance.INHERIT)

    async def set_inheritance(self, node_id: NodeId, inheritance: DirectoryInheritance) -> None:
        self.inheritance[node_id] = inheritance

    async def find_owner(self, node_id: NodeId) -> Ownership | NoOwnership:
        return self.owners.get(node_id, NoOwnership())

    async def get_owner(self, node_id: NodeId) -> Ownership:
        try:
            return self.owners[node_id]
        except KeyError as error:
            raise OwnershipNotFound() from error

    async def set_owner(self, ownership: Ownership) -> None:
        self.owners[ownership.node_id] = ownership

    async def list_grants(self, node_id: NodeId) -> list[AccessGrant]:
        return [grant for grant in self.grants.values() if grant.node_id == node_id]

    async def list_granted_node_ids(self, principals: frozenset[Principal]) -> frozenset[NodeId]:
        return frozenset(node_id for node_id, principal in self.grants if principal in principals)

    async def add_grant(self, grant: AccessGrant) -> None:
        await self.upsert(grant)

    async def upsert(self, grant: AccessGrant) -> None:
        self.grants[grant.node_id, grant.principal] = grant.model_copy(deep=True)

    async def remove_grant(self, node_id: NodeId, principal: Principal) -> None:
        self.grants.pop((node_id, principal), None)

    async def clear_node(self, node_id: NodeId) -> None:
        self.owners.pop(node_id, None)
        self.inheritance.pop(node_id, None)
        self.grants = {key: grant for key, grant in self.grants.items() if key[0] != node_id}


class SharingGroups:
    def __init__(self, identifiers: frozenset[str]) -> None:
        self.identifiers = identifiers
        self.reads = 0

    async def registered_groups(self) -> tuple[Group, ...]:
        self.reads += 1
        return tuple(
            Group(group_id=value, label=value, description="", revision=1)
            for value in self.identifiers
        )

    async def registered_group_ids(self) -> frozenset[str]:
        self.reads += 1
        return self.identifiers


class EmptyManagedDirectory:
    kinds: tuple[str, ...] = ()

    async def search(self, query: str, limit: int) -> tuple[DirectoryEntry, ...]:
        return ()

    async def lookup(self, targets: frozenset[GrantTarget]) -> tuple[DirectoryEntry, ...]:
        return ()

    async def require(self, target: GrantTarget) -> None:
        raise InvalidSharingPolicy


@dataclass(frozen=True)
class InMemorySharingSession:
    managed: ManagedDirectory
    users: ObservedUserDirectory
    namespace: NodeReader
    access_control: AccessControlDriver
    groups: RegisteredGroupReader
    grants: SharingGrantWriter

    async def owned_grants(self, node_ids: tuple[NodeId, ...]) -> dict[NodeId, tuple[AccessGrant, ...]]:
        return {
            node_id: tuple(await self.access_control.list_grants(node_id))
            for node_id in node_ids if isinstance(await self.access_control.find_owner(node_id), Ownership)
        }


class InMemorySharingTransactions:
    registry = DEFAULT_TARGET_REGISTRY

    def __init__(
        self, namespace: SharingNamespace, policies: SharingPolicies, groups: SharingGroups,
    ) -> None:
        self.users = InMemoryIdentityDirectory()
        self.namespace = namespace
        self.policies = policies
        self.groups = groups
        self._lock = Lock()

    def _session(self) -> InMemorySharingSession:
        return InMemorySharingSession(
            managed=EmptyManagedDirectory(),
            namespace=self.namespace, access_control=self.policies,
            groups=self.groups, grants=self.policies, users=self.users,
        )

    @asynccontextmanager
    async def read(self) -> AsyncIterator[SummarySession]:
        async with self._lock:
            yield self._session()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[SharingSession]:
        async with self._lock:
            previous = self.policies.grants.copy()
            inheritance = self.policies.inheritance.copy()
            try:
                yield self._session()
            except BaseException:
                self.policies.grants = previous
                self.policies.inheritance = inheritance
                raise
