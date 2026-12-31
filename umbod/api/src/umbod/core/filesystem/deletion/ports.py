from typing import Protocol

from ..authorization.managed import FilesystemCaller
from ..models import NodeId


class FilesystemDeletion(Protocol):
    async def check_delete_eligibility(self, snapshot: FilesystemCaller, node_id: NodeId) -> None: ...

    async def delete_file(
        self, snapshot: FilesystemCaller, node_id: NodeId, *, expected_revision: int,
    ) -> None: ...
