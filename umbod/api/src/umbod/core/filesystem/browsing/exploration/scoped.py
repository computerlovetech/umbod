from typing import Optional

from umbod.core.callers import CallerSnapshot

from ...authorization import FilesystemIdentityResolver, PermissionDenied, ResolvedIdentity, UnresolvedIdentity
from ...authorization.discovery import AuthorizationNode, EffectivePermissionEvaluator, mark_boundaries
from ...authorization.managed import ManagedFilesystemCaller
from ...models import NodeId, NodeKind, Permission, RootParent
from ...namespace import ROOT_ID
from ..ancestry import discoverable_breadcrumbs
from ..models import Breadcrumbs, NodeSummary
from ..service import discover_denied, summary
from .models import BrowseResult, BrowseScope, NodeCapabilities, NodeTarget
from .ports import BrowseScopeReader
from .service import BrowsingExplorer


class ScopedBrowsing:
    def __init__(self, scope: BrowseScope, identity: ResolvedIdentity) -> None:
        self.nodes = {node.id: summary(node) for node in scope.nodes}
        ancestry = tuple(AuthorizationNode(node_id=node.id, kind=node.kind, parent_id=node.parent_id) for node in scope.nodes)
        self.namespace_roots = frozenset(policy.root_node_id for policy in scope.namespaces)
        self.independent_ids = scope.independent_ids
        evaluator = EffectivePermissionEvaluator(
            identity, mark_boundaries(ancestry, scope.independent_ids),
            scope.ownerships, scope.grants, scope.namespaces,
        )
        self.permissions = {node_id: evaluator.permissions(node_id) for node_id in self.nodes}

    async def _discover(self, node_id: NodeId) -> Optional[NodeSummary]:
        if Permission.DISCOVER not in self.permissions.get(node_id, ()):
            return None
        return self.nodes.get(node_id)

    async def get_node(self, caller: CallerSnapshot, node_id: NodeId) -> NodeSummary:
        if isinstance(caller, ManagedFilesystemCaller):
            raise PermissionDenied()
        node = await self._discover(node_id)
        if node is None:
            raise discover_denied(node_id)
        if node.id in self.namespace_roots or Permission.DISCOVER not in self.permissions.get(node.parent_id, ()):
            return node.model_copy(update={"parent_id": RootParent()})
        return node

    async def get_breadcrumbs(self, caller: CallerSnapshot, node_id: NodeId) -> Breadcrumbs:
        if isinstance(caller, ManagedFilesystemCaller):
            raise PermissionDenied()
        return await discoverable_breadcrumbs(node_id, self._discover, self.namespace_roots)

    async def list_children(self, caller: CallerSnapshot, parent_id: NodeId) -> list[NodeSummary]:
        await self.get_node(caller, parent_id)
        return [
            node for node in self.nodes.values()
            if node.parent_id == parent_id and Permission.DISCOVER in self.permissions[node.id]
        ]


class ScopedBrowsingExplorer:
    def __init__(
        self, reader: BrowseScopeReader, resolver: FilesystemIdentityResolver,
    ) -> None:
        self._reader = reader
        self._resolver = resolver

    async def browse_node(self, caller: CallerSnapshot, node_id: NodeId) -> BrowseResult:
        if isinstance(caller, ManagedFilesystemCaller):
            raise PermissionDenied()
        identity = await self._resolver.resolve(caller)
        if isinstance(identity, UnresolvedIdentity):
            raise PermissionDenied()
        scope, identity = await self._reader.read_scope(node_id, identity)
        browsing = ScopedBrowsing(scope, identity)
        return await BrowsingExplorer(browsing).browse_node(
            caller, NodeTarget(type="node", node_id=node_id),
            lambda node: self._capabilities(browsing, node),
        )

    def _capabilities(self, browsing: ScopedBrowsing, node: NodeSummary) -> NodeCapabilities:
        permissions = browsing.permissions[node.id]
        editable = Permission.DISCOVER in permissions and Permission.WRITE in permissions
        parent_permissions = browsing.permissions.get(node.parent_id, frozenset())
        parent = browsing.nodes.get(node.parent_id)
        ordinary = node.id not in browsing.namespace_roots and node.id != ROOT_ID
        rename = editable and ordinary and parent is not None and parent.kind == NodeKind.DIRECTORY and {
            Permission.DISCOVER, Permission.WRITE,
        }.issubset(parent_permissions)
        directory = node.kind == NodeKind.DIRECTORY
        return NodeCapabilities(
            node_id=node.id, rename=rename, move=rename and node.id not in browsing.independent_ids,
            edit_description=editable, delete=not directory and Permission.DELETE in permissions,
            share=Permission.DISCOVER in permissions and Permission.SHARE in permissions,
            upload=directory and editable, create_directory=directory and editable,
        )
