from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from typing import TypeVar

from psycopg import OperationalError
from psycopg.errors import InsufficientPrivilege, LockNotAvailable, UndefinedTable
from psycopg_pool import PoolClosed, PoolTimeout, TooManyRequests

from umbod.core.persistence.ports import PersistenceBusyError, PersistenceOperationError

T = TypeVar("T")

_IO_STATES = frozenset({
    "53100",
    "57P01",
    "57P02",
    "57P03",
    "57P04",
    "57P05",
    "58000",
    "58030",
    "HV00N",
})


def _translate(error: OperationalError) -> RuntimeError | None:
    if isinstance(error, (LockNotAvailable, PoolTimeout, TooManyRequests)):
        return PersistenceBusyError("Persistence is busy")
    if isinstance(error, PoolClosed):
        return None
    state = error.sqlstate
    if state is None or state.startswith(("08", "28")) or state in _IO_STATES:
        return PersistenceOperationError("Persistence operation failed")
    return None


@contextmanager
def translate_operation_failure() -> Iterator[None]:
    try:
        yield
    except (UndefinedTable, InsufficientPrivilege):
        raise PersistenceOperationError("Persistence operation failed") from None
    except OperationalError as error:
        failure = _translate(error)
        if failure is None:
            raise
        raise failure from None


@asynccontextmanager
async def translate_session_failure(
    session: AbstractAsyncContextManager[T],
) -> AsyncIterator[T]:
    body_failure: InsufficientPrivilege | OperationalError | None = None
    try:
        async with session as connection:
            try:
                yield connection
            except (InsufficientPrivilege, OperationalError) as error:
                body_failure = error
                raise
    except InsufficientPrivilege as error:
        if error is body_failure:
            raise
        raise PersistenceOperationError("Persistence operation failed") from None
    except OperationalError as error:
        failure = _translate(error) if error is not body_failure else None
        if failure is None:
            raise
        raise failure from None
