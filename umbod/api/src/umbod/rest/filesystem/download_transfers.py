from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.filesystem.content import FilesystemContent
from umbod.core.filesystem.content.grants import DownloadGrants, InvalidDownloadGrant, VerifiedDownload
from umbod.core.filesystem.errors import MissingNode, RevisionConflict, WrongNodeKind

from .deps import get_download_grants, get_filesystem_content
from .downloads import download_response
from .errors import filesystem_errors


router = APIRouter()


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


@router.get("/downloads/{node_id:uuid}/transfer", response_class=Response)
async def transfer_download(
    node_id: UUID,
    grant: Annotated[VerifiedDownload, Depends(verify_download)],
    content: Annotated[FilesystemContent, Depends(get_filesystem_content)],
) -> Response:
    with filesystem_errors():
        try:
            download = await content.open_revision_download(grant.snapshot, node_id, expected_revision=grant.revision)
        except (PermissionDenied, MissingNode, WrongNodeKind, RevisionConflict):
            raise HTTPException(404) from None
    return await download_response(download)
