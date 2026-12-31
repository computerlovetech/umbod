from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Optional

from umbod.core.callers import CallerSnapshot

from ..authorization import (
    FilesystemAuthorization, FilesystemIdentityResolver, PermissionDenied,
    allows_resolved,
)
from ..authorization.managed import (
    FilesystemCaller, FilesystemIdentity, ManagedFilesystemCaller, ManagedNamespaceIdentity, authorized_identity,
)
from ..authorization.service import ManagedNodeAccess, managed_node_access, managed_visible_nodes
from ..errors import MissingNode, StorageFailure
from ..models import Node, NodeId, Permission, RootParent
from ..namespace import require_directory
from ..ports import NamespaceReader
from ..transactions import FilesystemReadSession, FilesystemSession, FilesystemTransactions
from .models import Breadcrumbs, NodeSummary
from .ancestry import discoverable_breadcrumbs


def summary(node: Node) -> NodeSummary:
    return NodeSummary(
        id=node.id,
        parent_id=node.parent_id,
        name=node.name,
        kind=node.kind,
        metadata=node.metadata.model_copy(deep=True),
        created_at=node.created_at,
        updated_at=node.updated_at,
        revision=node.revision,
    )


def managed_summary(access: ManagedNodeAccess) -> NodeSummary:
    node = summary(access.node)
    if not access.parent_visible or node.id == access.authority.policy.root_node_id:
        return node.model_copy(update={"parent_id": RootParent()})
    return node


def discover_denied(node_id: NodeId) -> PermissionDenied:
    return PermissionDenied(f"discover denied for node {node_id}")


class _NodeReads:
    def __init__(
        self, namespace: NamespaceReader, require_discover: Callable[[NodeId], Awaitable[None]],
    ) -> None:
        self._namespace = namespace
        self._require_discover = require_discover

    async def get_node(self, node_id: NodeId) -> NodeSummary:
        await self._require_discover(node_id)
        try:
            node = await self._namespace.get_node(node_id)
        except MissingNode:
            raise discover_denied(node_id) from None
        if not isinstance(node.parent_id, RootParent):
            try:
                await self._require_discover(node.parent_id)
            except PermissionDenied:
                return summary(node).model_copy(update={"parent_id": RootParent()})
        return summary(node)

    async def list_children(self, parent_id: NodeId) -> Sequence[NodeSummary]:
        await self._require_discover(parent_id)
        try:
            require_directory(await self._namespace.get_node(parent_id))
            children = await self._namespace.list_children(parent_id)
        except MissingNode:
            raise discover_denied(parent_id) from None
        return await self._visible_children(parent_id, children)

    async def _visible_children(self, _parent_id: NodeId, children: Sequence[Node], /) -> list[NodeSummary]:
        visible: list[NodeSummary] = []
        for child in children:
            try:
                await self._require_discover(child.id)
            except PermissionDenied:
                continue
            visible.append(summary(child))
        return visible


class _SessionReads(_NodeReads):
    def __init__(
        self, session: FilesystemReadSession | FilesystemSession, identity: FilesystemIdentity,
    ) -> None:
        async def require(node_id: NodeId) -> None:
            if not await allows_resolved(
                identity, node_id, Permission.DISCOVER, session.namespace, session.access_control,
            ):
                raise discover_denied(node_id)

        super().__init__(session.namespace, require)
        self._access_control = session.access_control
        self._identity = identity

    async def get_node(self, node_id: NodeId) -> NodeSummary:
        if not isinstance(self._identity, ManagedNamespaceIdentity):
            return await super().get_node(node_id)
        [access] = await managed_node_access(self._identity, (node_id,))
        return managed_summary(access)

    async def _visible_children(self, parent_id: NodeId, children: Sequence[Node], /) -> list[NodeSummary]:
        if not isinstance(self._identity, ManagedNamespaceIdentity):
            return await super()._visible_children(parent_id, children)
        ids = tuple(child.id for child in children if child.parent_id == parent_id)
        visible = await managed_visible_nodes(self._identity, ids)
        return [managed_summary(access) for access in visible if access.node.parent_id == parent_id]

    async def get_breadcrumbs(self, node_id: NodeId) -> Breadcrumbs:
        async def discover(current_id: NodeId) -> Optional[NodeSummary]:
            try:
                await self._require_discover(current_id)
            except PermissionDenied:
                return None
            try:
                return summary(await self._namespace.get_node(current_id))
            except MissingNode:
                raise StorageFailure("Invalid filesystem ancestry") from None

        policies = (
            self._identity.policies if isinstance(self._identity, ManagedNamespaceIdentity)
            else await self._access_control.list_namespace_policies()
        )
        roots = frozenset(policy.root_node_id for policy in policies)
        return await discoverable_breadcrumbs(node_id, discover, roots)


def _session_required(caller: FilesystemCaller) -> bool:
    return isinstance(caller, ManagedFilesystemCaller) or caller.direct_grants_allowed


class BrowsingService:
    def __init__(
        self, namespace: NamespaceReader, authorization: FilesystemAuthorization,
        resolver: FilesystemIdentityResolver, transactions: FilesystemTransactions,
    ) -> None:
        self._namespace = namespace
        self._authorization = authorization
        self._resolver = resolver
        self._transactions = transactions

    def _human_reads(self, caller: CallerSnapshot) -> _NodeReads:
        async def require(node_id: NodeId) -> None:
            try:
                await self._authorization.require(caller, node_id, Permission.DISCOVER)
            except PermissionDenied:
                raise discover_denied(node_id) from None

        return _NodeReads(self._namespace, require)

    @asynccontextmanager
    async def _open_session(self, caller: FilesystemCaller) -> AsyncIterator[FilesystemReadSession | FilesystemSession]:
        if _session_required(caller):
            async with self._transactions.read() as read:
                if await read.namespace.root_exists():
                    yield read
                    return
        async with self._transactions.transaction() as transaction:
            yield transaction

    @asynccontextmanager
    async def session(self, caller: FilesystemCaller) -> AsyncIterator[_SessionReads]:
        async with (
            self._open_session(caller) as session,
            authorized_identity(self._resolver, caller, session.access_control) as identity,
        ):
            yield _SessionReads(session, identity)

    async def get_breadcrumbs(self, caller: FilesystemCaller, node_id: NodeId) -> Breadcrumbs:
        try:
            async with self.session(caller) as reads:
                return await reads.get_breadcrumbs(node_id)
        except PermissionDenied:
            raise discover_denied(node_id) from None

    async def get_node(self, caller: FilesystemCaller, node_id: NodeId) -> NodeSummary:
        if _session_required(caller):
            async with self.session(caller) as reads:
                return await reads.get_node(node_id)
        return await self._human_reads(caller).get_node(node_id)

    async def list_children(self, caller: FilesystemCaller, parent_id: NodeId) -> Sequence[NodeSummary]:
        if _session_required(caller):
            async with self.session(caller) as reads:
                return await reads.list_children(parent_id)
        return await self._human_reads(caller).list_children(parent_id)
