from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Protocol, runtime_checkable

from umbod.core.persistence import ReadSession

from .namespaces.models import NamespacePolicy
from .models import (
    AccessGrant,
    DirectoryInheritance,
    NoOwnership,
    Ownership,
    Principal,
    ContentRef,
    Node,
    NodeId,
    NodeKind,
    NodeMetadata,
    NodeUpdate,
    StorageKey,
)

ByteStream = AsyncIterator[bytes]


class NodeReader(Protocol):
    async def get_node(self, node_id: NodeId) -> Node: ...


class NamespaceReader(NodeReader, Protocol):
    async def list_children(self, parent_id: NodeId) -> Sequence[Node]: ...


class NamespaceDriver(NamespaceReader, Protocol):
    async def get_root(self) -> Node: ...
    async def create_node(
        self,
        parent_id: NodeId,
        name: str,
        kind: NodeKind,
        metadata: NodeMetadata,
    ) -> Node: ...
    async def update_node(
        self,
        node_id: NodeId,
        *,
        content: ContentRef,
        expected_revision: int,
    ) -> Node: ...
    async def update_metadata(
        self, node_id: NodeId, *, metadata: NodeMetadata, expected_revision: int,
    ) -> Node: ...
    async def update_details(
        self, node_id: NodeId, *, details: NodeUpdate, expected_revision: int,
    ) -> Node: ...
    async def delete_node(self, node_id: NodeId, *, expected_revision: int) -> None: ...


class AccessControlReader(Protocol):
    async def get_inheritance(self, node_id: NodeId) -> DirectoryInheritance: ...
    async def list_namespace_policies(self) -> list[NamespacePolicy]: ...
    async def find_owner(self, node_id: NodeId) -> Ownership | NoOwnership: ...
    async def get_owner(self, node_id: NodeId) -> Ownership: ...
    async def list_grants(self, node_id: NodeId) -> Sequence[AccessGrant]: ...
    async def list_granted_node_ids(self, principals: frozenset[Principal]) -> frozenset[NodeId]: ...


@runtime_checkable
class SessionAccess(AccessControlReader, Protocol):
    @property
    def authorization_session(self) -> ReadSession: ...
    async def independent_ids(self, node_ids: tuple[NodeId, ...]) -> frozenset[NodeId]: ...


@runtime_checkable
class AuthorizationReadSource(Protocol):
    def authorization_read(self) -> AbstractAsyncContextManager[tuple[NodeReader, SessionAccess]]: ...


class AccessControlDriver(AccessControlReader, Protocol):
    async def set_inheritance(self, node_id: NodeId, inheritance: DirectoryInheritance) -> None: ...
    async def set_owner(self, ownership: Ownership) -> None: ...
    async def add_grant(self, grant: AccessGrant) -> None: ...
    async def remove_grant(self, node_id: NodeId, principal: Principal) -> None: ...
    async def clear_node(self, node_id: NodeId) -> None: ...


class ContentDriver(Protocol):
    async def put(self, data: ByteStream) -> ContentRef: ...
    def get(self, key: StorageKey) -> ByteStream: ...
