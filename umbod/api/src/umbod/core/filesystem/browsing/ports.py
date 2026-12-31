from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from typing import Protocol, runtime_checkable

from ..authorization.managed import FilesystemCaller
from ..models import NodeId
from .models import Breadcrumbs, NodeSummary


class BrowsingView(Protocol):
    async def get_breadcrumbs(self, node_id: NodeId) -> Breadcrumbs: ...
    async def get_node(self, node_id: NodeId) -> NodeSummary: ...
    async def list_children(self, parent_id: NodeId) -> Sequence[NodeSummary]: ...


@runtime_checkable
class TransactionalBrowsing(Protocol):
    def session(self, caller: FilesystemCaller) -> AbstractAsyncContextManager[BrowsingView]: ...


class FilesystemBrowsing(Protocol):
    async def get_breadcrumbs(self, caller: FilesystemCaller, node_id: NodeId) -> Breadcrumbs: ...

    async def get_node(self, caller: FilesystemCaller, node_id: NodeId) -> NodeSummary: ...

    async def list_children(
        self, caller: FilesystemCaller, parent_id: NodeId
    ) -> Sequence[NodeSummary]: ...
