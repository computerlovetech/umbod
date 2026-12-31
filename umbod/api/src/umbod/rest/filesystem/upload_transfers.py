from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from umbod.core.filesystem.authorization.binding import TransferAuthority
from umbod.core.filesystem.uploads import UploadService

from .deps import get_filesystem_uploads, get_transfer_authority
from .errors import filesystem_errors


router = APIRouter()


@router.put("/uploads/{upload_id}/transfer", status_code=204)
async def transfer_upload(
    upload_id: UUID, request: Request,
    authority: Annotated[TransferAuthority, Depends(get_transfer_authority)],
    uploads: Annotated[UploadService, Depends(get_filesystem_uploads)],
) -> Response:
    try:
        with filesystem_errors():
            await uploads.put_delegated(
                upload_id, request.headers.get("x-umbod-upload-token", ""),
                request.headers.get("content-type", ""), request.stream(), authority=authority,
            )
    except HTTPException as error:
        error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
        raise
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
