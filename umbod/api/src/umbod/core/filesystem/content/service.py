from umbod.core.callers import CallerSnapshot

from ..access.models import CallerNodeSummary
from ..access.service import project_mutation_result_access
from ..authorization import FilesystemIdentityResolver, PermissionDenied
from ..authorization.managed import FilesystemCaller, ManagedNamespaceIdentity, authorized_identity
from ..authorization.service import managed_node_access, resolved_permissions
from ..browsing import NodeSummary, summary
from ..browsing.service import managed_summary
from ..errors import NameCollision, RevisionConflict, WrongNodeKind
from ..models import ContentRef, EmptyContent, NodeId, NodeKind, NodeMetadata, Permission
from ..namespace import validate_name
from ..ports import ByteStream, ContentDriver
from ..transactions import FilesystemTransactions, WriteTransactions
from .operations import publish_file, require_access, require_destination, require_human
from .errors import UploadTooLarge
from .models import ContentDownload
from .delivery import ExternalDownloadInstructions, ExternalDownloadRequest, ExternalDownloadTransfer


async def empty_stream() -> ByteStream:
    yield b""


class ContentService:
    def __init__(
        self, resolver: FilesystemIdentityResolver, transactions: FilesystemTransactions,
        content: ContentDriver, max_upload_bytes: int,
    ) -> None:
        if max_upload_bytes < 0:
            raise ValueError("Upload limit must be nonnegative")
        self._resolver = resolver
        self._transactions = transactions
        self._writes = WriteTransactions(transactions.transaction, resolver)
        self._content = content
        self._max_upload_bytes = max_upload_bytes

    async def authorize_upload(self, snapshot: CallerSnapshot, parent_id: NodeId) -> None:
        require_human(snapshot)
        async with self._writes.authorized(snapshot) as (session, identity):
            await require_destination(session, identity, parent_id)

    async def _bounded(self, data: ByteStream) -> ByteStream:
        size = 0
        async for chunk in data:
            size += len(chunk)
            if size > self._max_upload_bytes:
                raise UploadTooLarge("Upload exceeds configured byte limit")
            yield chunk

    async def upload(
        self, snapshot: CallerSnapshot, parent_id: NodeId, name: str,
        metadata: NodeMetadata, data: ByteStream,
    ) -> NodeSummary:
        require_human(snapshot)
        async with self._writes.authorized(snapshot) as (session, identity):
            await require_destination(session, identity, parent_id)
            validate_name(name)
            if any(child.name == name for child in await session.namespace.list_children(parent_id)):
                raise NameCollision(name)
        content = await self._content.put(self._bounded(data))
        async with self._writes.authorized(snapshot) as (session, identity):
            await require_destination(session, identity, parent_id)
            return await publish_file(session, identity, parent_id, name, metadata, content)

    async def replace_content(
        self, snapshot: FilesystemCaller, node_id: NodeId, data: ByteStream, *, expected_revision: int,
    ) -> CallerNodeSummary:
        async with self._writes.authorized(snapshot) as (session, identity):
            await require_access(session, identity, node_id, Permission.WRITE)
            node = await session.namespace.get_node(node_id)
            if node.kind != NodeKind.FILE:
                raise WrongNodeKind(str(node_id))
            if node.revision != expected_revision:
                raise RevisionConflict(str(node_id))

        content = await self._content.put(self._bounded(data))
        async with self._writes.authorized(snapshot) as (session, identity):
            await require_access(session, identity, node_id, Permission.WRITE)
            updated = await session.namespace.update_node(
                node_id, content=content, expected_revision=expected_revision,
            )
            return await project_mutation_result_access(session, identity, summary(updated))

    async def _download_source(
        self, snapshot: FilesystemCaller, node_id: NodeId,
    ) -> tuple[NodeSummary, ContentRef | EmptyContent]:
        async with (
            self._transactions.read() as session,
            authorized_identity(self._resolver, snapshot, session.access_control) as identity,
        ):
            if isinstance(identity, ManagedNamespaceIdentity):
                access, = await managed_node_access(identity, (node_id,))
                if Permission.READ not in access.authority.permissions:
                    raise PermissionDenied()
                node = access.node
                result = managed_summary(access)
            else:
                permissions = await resolved_permissions(identity, node_id, session.namespace, session.access_control)
                if not {Permission.DISCOVER, Permission.READ} <= permissions:
                    raise PermissionDenied()
                node = await session.namespace.get_node(node_id)
                result = summary(node)
            if node.kind != NodeKind.FILE:
                raise WrongNodeKind(str(node_id))
            return result, node.content

    async def require_current_read(
        self, snapshot: FilesystemCaller, node_id: NodeId, *, expected_revision: int,
    ) -> None:
        node, _ = await self._download_source(snapshot, node_id)
        if node.revision != expected_revision:
            raise RevisionConflict(str(node_id))

    def _stream_download(self, node: NodeSummary, content: ContentRef | EmptyContent) -> ContentDownload:
        if isinstance(content, EmptyContent):
            return ContentDownload(node=node, data=empty_stream(), size=0)
        return ContentDownload(node=node, data=self._content.get(content.key), size=content.size)

    async def open_download(self, snapshot: FilesystemCaller, node_id: NodeId) -> ContentDownload:
        node, content = await self._download_source(snapshot, node_id)
        return self._stream_download(node, content)

    async def open_revision_download(
        self, snapshot: FilesystemCaller, node_id: NodeId, *, expected_revision: int,
    ) -> ContentDownload:
        node, content = await self._download_source(snapshot, node_id)
        if node.revision != expected_revision:
            raise RevisionConflict(str(node_id))
        return self._stream_download(node, content)

    async def prepare_download(
        self, snapshot: CallerSnapshot, node_id: NodeId,
    ) -> ContentDownload | ExternalDownloadInstructions:
        require_human(snapshot)
        node, content = await self._download_source(snapshot, node_id)
        if isinstance(content, ContentRef) and isinstance(self._content, ExternalDownloadTransfer):
            return await self._content.prepare_download(ExternalDownloadRequest(
                content=content, name=node.name, metadata=node.metadata,
            ))
        return self._stream_download(node, content)
