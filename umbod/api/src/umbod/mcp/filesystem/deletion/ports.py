from enum import Enum
from typing import Protocol, Union

from fastmcp.tools import InputRequiredToolResult

from umbod.core.filesystem.authorization.managed import FilesystemCaller
from umbod.core.filesystem.browsing import NodeSummary

from .models import DeleteFileCommand


class FileDeletionApproval(Enum):
    APPROVED = "approved"
    DENIED = "denied"


class FileDeletionApprovalPolicy(Protocol):
    async def read_mcp_filesystem_enabled(self) -> bool: ...

    async def requires_mcp_file_deletion_approval(self) -> bool: ...


class FilesystemDeletionApproval(Protocol):
    async def confirm(
        self, caller: FilesystemCaller, command: DeleteFileCommand, node: NodeSummary,
    ) -> Union[FileDeletionApproval, InputRequiredToolResult]: ...
