from dataclasses import replace
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from umbod.core.filesystem import ByteStream, StorageFailure
from umbod.core.filesystem.authorization.binding import TransferAuthority
from umbod.core.filesystem.authorization.managed import FilesystemCaller
from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.filesystem.content import FilesystemContent
from umbod.core.filesystem.content.grants import DownloadGrants, InvalidDownloadGrant, VerifiedDownload
from umbod.core.filesystem.errors import MissingNode, RevisionConflict, WrongNodeKind

from .deps import get_download_grants, get_filesystem_content, get_transfer_authority
from .downloads import close_stream, download_response
from .errors import filesystem_errors


router = APIRouter()
_DENIED = (PermissionDenied, MissingNode, WrongNodeKind, RevisionConflict)
_CHUNK_LIMIT = 1024 * 1024


def verify_download(
    node_id: UUID, request: Request,
    grants: Annotated[DownloadGrants, Depends(get_download_grants)],
) -> VerifiedDownload:
    tokens = request.query_params.getlist("token")
    request.scope["query_string"] = b""
    if len(tokens) != 1:
        raise HTTPException(404)
    try:
        return grants.verify(tokens[0], node_id)
    except InvalidDownloadGrant:
        raise HTTPException(404) from None


async def _authorized_chunks(
    stream: ByteStream, content: FilesystemContent, caller: FilesystemCaller, node_id: UUID, revision: int,
) -> ByteStream:
    started = False
    try:
        async for chunk in stream:
            for offset in range(0, len(chunk), _CHUNK_LIMIT):
                await content.require_current_read(caller, node_id, expected_revision=revision)
                started = True
                yield chunk[offset:offset + _CHUNK_LIMIT]
        if not started:
            await content.require_current_read(caller, node_id, expected_revision=revision)
    except _DENIED:
        if started:
            raise StorageFailure("Filesystem operation failed.") from None
        raise HTTPException(404) from None
    finally:
        await close_stream(stream)


@router.get("/downloads/{node_id:uuid}/transfer", response_class=Response)
async def transfer_download(
    node_id: UUID,
    grant: Annotated[VerifiedDownload, Depends(verify_download)],
    content: Annotated[FilesystemContent, Depends(get_filesystem_content)],
    authority: Annotated[TransferAuthority, Depends(get_transfer_authority)],
) -> Response:
    with filesystem_errors():
        try:
            caller = grant.resolve(authority)
            download = await content.open_revision_download(caller, node_id, expected_revision=grant.revision)
        except _DENIED:
            raise HTTPException(404) from None
    stream = _authorized_chunks(download.data, content, caller, node_id, grant.revision)
    return await download_response(replace(download, data=stream))
