from typing import Protocol

from umbod.core.callers import CallerSnapshot

from ..access.models import CallerNodeSummary
from ..authorization.managed import FilesystemCaller
from ..browsing import NodeSummary
from ..models import NodeId, NodeMetadata
from ..ports import ByteStream
from .models import ContentDownload
from .delivery import ExternalDownloadInstructions


class FilesystemContent(Protocol):
    async def authorize_upload(self, snapshot: CallerSnapshot, parent_id: NodeId) -> None: ...

    async def upload(
        self, snapshot: CallerSnapshot, parent_id: NodeId, name: str,
        metadata: NodeMetadata, data: ByteStream,
    ) -> NodeSummary: ...

    async def replace_content(
        self, snapshot: FilesystemCaller, node_id: NodeId, data: ByteStream, *, expected_revision: int,
    ) -> CallerNodeSummary: ...

    async def prepare_download(
        self, snapshot: CallerSnapshot, node_id: NodeId,
    ) -> ContentDownload | ExternalDownloadInstructions: ...

    async def open_download(self, snapshot: FilesystemCaller, node_id: NodeId) -> ContentDownload: ...

    async def require_current_read(
        self, snapshot: FilesystemCaller, node_id: NodeId, *, expected_revision: int,
    ) -> None: ...

    async def open_revision_download(
        self, snapshot: FilesystemCaller, node_id: NodeId, *, expected_revision: int,
    ) -> ContentDownload: ...
