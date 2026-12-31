from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Literal

from umbod.core.callers import CallerSnapshot

from ...authorization import PermissionDenied
from ...authorization.managed import FilesystemCaller, ManagedFilesystemCaller
from ...errors import StorageFailure, WrongNodeKind
from ...models import NodeId, NodeKind
from ..models import Breadcrumbs, NodeSummary
from ..ports import BrowsingView, FilesystemBrowsing, TransactionalBrowsing
from .models import (
    BrowseResult, NodeCapabilities,
    DirectoryListing, DirectoryTree, ListingLimits, NodeInspection, NodeTarget,
    Target, TreeEntry, TreeLimits,
)


def require_directory(node: NodeSummary) -> None:
    if node.kind != NodeKind.DIRECTORY:
        raise WrongNodeKind(str(node.id))


def child_order(node: NodeSummary) -> tuple[bool, str, str, str]:
    return node.kind != NodeKind.DIRECTORY, node.name.casefold(), node.name, str(node.id)


class _CallerReads:
    def __init__(self, browsing: FilesystemBrowsing, caller: CallerSnapshot) -> None:
        self._browsing = browsing
        self._caller = caller

    async def get_node(self, node_id: NodeId) -> NodeSummary:
        return await self._browsing.get_node(self._caller, node_id)

    async def get_breadcrumbs(self, node_id: NodeId) -> Breadcrumbs:
        return await self._browsing.get_breadcrumbs(self._caller, node_id)

    async def list_children(self, parent_id: NodeId) -> Sequence[NodeSummary]:
        return await self._browsing.list_children(self._caller, parent_id)


class BrowsingExplorer:
    def __init__(self, browsing: FilesystemBrowsing) -> None:
        self._browsing = browsing

    @asynccontextmanager
    async def _view(self, caller: FilesystemCaller) -> AsyncIterator[BrowsingView]:
        if isinstance(caller, ManagedFilesystemCaller):
            if not isinstance(self._browsing, TransactionalBrowsing):
                raise PermissionDenied()
            async with self._browsing.session(caller) as view:
                yield view
        else:
            yield _CallerReads(self._browsing, caller)

    async def _children(
        self, view: BrowsingView, node: NodeSummary, visited: set[NodeId]
    ) -> list[NodeSummary]:
        children = list(await view.list_children(node.id))
        for child in children:
            if child.id in visited:
                raise StorageFailure("Invalid filesystem hierarchy")
            visited.add(child.id)
        return sorted(children, key=child_order)

    async def _inspect(self, view: BrowsingView, target: Target) -> NodeInspection:
        if not isinstance(target, NodeTarget):
            raise PermissionDenied("Filesystem target requires a namespace node")
        node = await view.get_node(target.node_id)
        breadcrumbs = await view.get_breadcrumbs(node.id)
        return NodeInspection(node=node, breadcrumbs=breadcrumbs)

    async def inspect_node(self, caller: FilesystemCaller, target: Target) -> NodeInspection:
        async with self._view(caller) as view:
            return await self._inspect(view, target)

    async def list_directory(
        self, caller: FilesystemCaller, target: Target, limits: ListingLimits
    ) -> DirectoryListing:
        async with self._view(caller) as view:
            inspection = await self._inspect(view, target)
            require_directory(inspection.node)
            children = await self._children(view, inspection.node, {inspection.node.id})
        return DirectoryListing(
            node=inspection.node, breadcrumbs=inspection.breadcrumbs,
            entries=children[:limits.max_entries], truncated=len(children) > limits.max_entries,
        )

    async def read_tree(
        self, caller: FilesystemCaller, target: Target, limits: TreeLimits
    ) -> DirectoryTree:
        async with self._view(caller) as view:
            inspection = await self._inspect(view, target)
            require_directory(inspection.node)
            entries: list[TreeEntry] = []
            visited = {inspection.node.id}
            expansion = await self._expand(view, inspection.node, 0, limits, entries, visited)
        return DirectoryTree(
            node=inspection.node, breadcrumbs=inspection.breadcrumbs,
            entries=entries, expansion=expansion,
        )

    async def _expand(
        self, view: BrowsingView, node: NodeSummary, depth: int,
        limits: TreeLimits, entries: list[TreeEntry], visited: set[NodeId],
    ) -> Literal["expanded", "entry_limit"]:
        children = await self._children(view, node, visited)
        for child in children:
            if len(entries) == limits.max_entries:
                return "entry_limit"
            entry_depth = depth + 1
            position = len(entries)
            expansion: Literal["file", "expanded", "depth_limit", "entry_limit"] = "file"
            if child.kind == NodeKind.DIRECTORY:
                expansion = "depth_limit" if entry_depth == limits.depth else "entry_limit"
            entries.append(TreeEntry(node=child, depth=entry_depth, expansion=expansion))
            if child.kind == NodeKind.DIRECTORY and entry_depth < limits.depth:
                if len(entries) < limits.max_entries:
                    expansion = await self._expand(
                        view, child, entry_depth, limits, entries, visited,
                    )
                    entries[position] = TreeEntry(
                        node=child, depth=entry_depth, expansion=expansion,
                    )
        return "expanded"

    async def browse_node(
        self, caller: CallerSnapshot, target: Target,
        capabilities: Callable[[NodeSummary], NodeCapabilities],
    ) -> BrowseResult:
        if isinstance(caller, ManagedFilesystemCaller):
            raise PermissionDenied()
        async with self._view(caller) as view:
            inspection = await self._inspect(view, target)
            entries = (
                await self._children(view, inspection.node, {inspection.node.id})
                if inspection.node.kind == NodeKind.DIRECTORY else []
            )
        return BrowseResult(
            node=inspection.node, breadcrumbs=inspection.breadcrumbs, entries=entries,
            truncated=False, capabilities=[capabilities(node) for node in [inspection.node, *entries]],
        )
