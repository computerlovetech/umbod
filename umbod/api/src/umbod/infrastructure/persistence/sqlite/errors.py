import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from typing import TypeVar

from umbod.core.persistence.ports import PersistenceBusyError, PersistenceOperationError
from umbod.core.persistence.query import PersistenceDecodingError

T = TypeVar("T")

_IO_CODES = frozenset({
    sqlite3.SQLITE_CANTOPEN,
    sqlite3.SQLITE_CORRUPT,
    sqlite3.SQLITE_FULL,
    sqlite3.SQLITE_IOERR,
    sqlite3.SQLITE_NOTADB,
    sqlite3.SQLITE_PERM,
    sqlite3.SQLITE_PROTOCOL,
    sqlite3.SQLITE_READONLY,
})


def _translate(error: sqlite3.DatabaseError | OSError) -> RuntimeError | None:
    if isinstance(error, OSError):
        return PersistenceOperationError("Persistence operation failed")
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return PersistenceBusyError("Persistence is busy")
    if code in _IO_CODES:
        return PersistenceOperationError("Persistence operation failed")
    return None


def _is_missing_table(error: sqlite3.DatabaseError) -> bool:
    return (
        isinstance(error, sqlite3.OperationalError)
        and getattr(error, "sqlite_errorcode", 0) == sqlite3.SQLITE_ERROR
        and str(error).startswith("no such table: ")
    )


@contextmanager
def translate_operation_failure() -> Iterator[None]:
    try:
        yield
    except sqlite3.DatabaseError as error:
        if _is_missing_table(error):
            raise PersistenceOperationError("Persistence operation failed") from None
        failure = _translate(error)
        if failure is None:
            raise
        raise failure from None


@contextmanager
def translate_fetch_failure(table_name: str) -> Iterator[None]:
    try:
        yield
    except sqlite3.OperationalError as error:
        if hasattr(error, "sqlite_errorcode") or not str(error).startswith("Could not decode to UTF-8 column "):
            raise
        failure = PersistenceDecodingError(table_name, "row", ValueError("Invalid UTF-8 text"))
    else:
        return
    raise failure from None


@asynccontextmanager
async def translate_session_failure(
    session: AbstractAsyncContextManager[T],
) -> AsyncIterator[T]:
    body_failure: sqlite3.DatabaseError | OSError | None = None
    try:
        async with session as connection:
            try:
                yield connection
            except (sqlite3.DatabaseError, OSError) as error:
                body_failure = error
                raise
    except (sqlite3.DatabaseError, OSError) as error:
        failure = _translate(error) if error is not body_failure else None
        if failure is None:
            raise
        raise failure from None
