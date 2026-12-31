from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager

from umbod.core.persistence import Database, DatabaseSession, TransactionMode
from ..authorization.errors import PermissionDenied
from ..sharing.errors import InvalidSharingPolicy, SharingPolicyUnavailable
from ..content.errors import UploadTooLarge
from ..uploads.errors import UploadSessionError
from ..errors import PolicyConflict, PolicyRevisionConflict, PolicyUnavailable
from ..errors import (
    InvalidMove,
    RootMutation,
    InvalidName,
    MissingNode,
    NameCollision,
    OwnershipNotFound,
    RevisionConflict,
    StorageFailure,
    WrongNodeKind,
)


@asynccontextmanager
async def storage_session(
    database: Database, mode: TransactionMode
) -> AsyncIterator[DatabaseSession]:
    with storage_errors("Filesystem persistence failed"):
        async with database.session(mode=mode) as session:
            yield session


@contextmanager
def storage_errors(message: str) -> Iterator[None]:
    try:
        yield
    except (
        PermissionDenied,
        InvalidSharingPolicy,
        SharingPolicyUnavailable,
        UploadTooLarge,
        UploadSessionError,
        PolicyConflict,
        PolicyUnavailable,
        PolicyRevisionConflict,
        InvalidMove,
        RootMutation,
        InvalidName,
        MissingNode,
        NameCollision,
        OwnershipNotFound,
        RevisionConflict,
        WrongNodeKind,
        StorageFailure,
    ):
        raise
    except Exception as error:
        raise StorageFailure(message) from error
