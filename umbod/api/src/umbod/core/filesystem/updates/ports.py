from typing import Protocol

from ..authorization.managed import FilesystemCaller
from ..access import CallerNodeSummary
from ..models import NodeId
from .models import NodePatch


class FilesystemNodeUpdates(Protocol):
    async def check_update_eligibility(self, snapshot: FilesystemCaller, node_id: NodeId) -> None: ...

    async def update_node(
        self, snapshot: FilesystemCaller, node_id: NodeId, patch: NodePatch, *, expected_revision: int,
    ) -> CallerNodeSummary: ...
