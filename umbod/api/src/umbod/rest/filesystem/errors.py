from collections.abc import Iterator
from contextlib import contextmanager
from typing import NamedTuple

from fastapi import HTTPException

from umbod.core.filesystem import (
    InvalidName,
    NameCollision,
    StorageFailure,
    WrongNodeKind,
)
from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.filesystem.content import UploadTooLarge
from umbod.core.filesystem.errors import InvalidMove, RevisionConflict, RootMutation
from umbod.core.filesystem.sharing import InvalidSharingPolicy, SharingPolicyUnavailable
from umbod.core.filesystem.uploads.errors import (
    UploadChecksumMismatch,
    UploadConflict,
    UploadExpired,
    UploadLengthMismatch,
    UploadMediaTypeMismatch,
)


class _FilesystemErrorResponse(NamedTuple):
    status: int
    code: str
    message: str


_ERROR_RESPONSES: dict[type[Exception], _FilesystemErrorResponse] = {
    PermissionDenied: _FilesystemErrorResponse(
        403, "filesystem_permission_denied", "Filesystem access denied."
    ),
    InvalidSharingPolicy: _FilesystemErrorResponse(
        422, "filesystem_sharing_invalid", "Invalid filesystem sharing policy."
    ),
    SharingPolicyUnavailable: _FilesystemErrorResponse(
        503, "filesystem_policy_unavailable", "Filesystem policy is unavailable."
    ),
    UploadTooLarge: _FilesystemErrorResponse(
        413, "filesystem_upload_too_large", "Upload exceeds the configured size limit."
    ),
    UploadExpired: _FilesystemErrorResponse(
        410, "filesystem_upload_expired", "Upload session expired."
    ),
    UploadConflict: _FilesystemErrorResponse(
        409, "filesystem_upload_conflict", "Upload is not in the required state."
    ),
    UploadChecksumMismatch: _FilesystemErrorResponse(
        422, "filesystem_upload_checksum_mismatch", "Upload checksum does not match."
    ),
    UploadLengthMismatch: _FilesystemErrorResponse(
        422,
        "filesystem_upload_length_mismatch",
        "Upload length does not match declared size.",
    ),
    UploadMediaTypeMismatch: _FilesystemErrorResponse(
        415,
        "filesystem_upload_media_type",
        "Upload content type does not match metadata.",
    ),
    InvalidName: _FilesystemErrorResponse(
        422, "filesystem_invalid_name", "Invalid filesystem name."
    ),
    NameCollision: _FilesystemErrorResponse(
        409, "filesystem_name_collision", "Filesystem name already exists."
    ),
    InvalidMove: _FilesystemErrorResponse(
        409, "filesystem_invalid_move", "Invalid filesystem destination."
    ),
    RootMutation: _FilesystemErrorResponse(
        409,
        "filesystem_root_protected",
        "The filesystem root cannot be renamed or moved.",
    ),
    RevisionConflict: _FilesystemErrorResponse(
        412, "filesystem_revision_conflict", "Filesystem revision does not match."
    ),
    WrongNodeKind: _FilesystemErrorResponse(
        409, "filesystem_wrong_node_kind", "Invalid filesystem node kind."
    ),
    StorageFailure: _FilesystemErrorResponse(
        500, "filesystem_storage_failure", "Filesystem operation failed."
    ),
}
_FILESYSTEM_ERRORS = tuple(_ERROR_RESPONSES)


@contextmanager
def filesystem_errors() -> Iterator[None]:
    try:
        yield
    except _FILESYSTEM_ERRORS as error:
        for error_type, response in _ERROR_RESPONSES.items():
            if isinstance(error, error_type):
                raise HTTPException(
                    response.status,
                    detail={"code": response.code, "message": response.message},
                ) from None
        raise
