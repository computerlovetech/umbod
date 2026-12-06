import asyncio
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from enum import Enum, auto
from typing import Generic, TypeVar

from umbod.async_lifecycle import complete_cleanup
from .ports import ConnectionDriver

T = TypeVar("T")
_EXCEPTION_ATTRIBUTES = vars(BaseException)["__dict__"]


class ConnectionPoolUnavailableError(RuntimeError):
    pass


class _State(Enum):
    NEW = auto()
    OPEN = auto()
    CLOSING = auto()
    CLOSED = auto()


def _is_cleanup_failure(error: BaseException) -> bool:
    if isinstance(error, BaseExceptionGroup):
        return all(_is_cleanup_failure(item) for item in error.exceptions)
    return isinstance(error, (Exception, asyncio.CancelledError))


async def _cleanup_after_failure(operation: Awaitable[None], primary: BaseException, stage: str) -> None:
    try:
        await operation
    except BaseException as error:
        if not _is_cleanup_failure(error):
            raise
        attributes = _EXCEPTION_ATTRIBUTES.__get__(primary)
        notes = attributes.get("__notes__")
        previous = notes if type(notes) is list else []
        attributes["__notes__"] = [*previous, f"Connection pool cleanup raised while {stage}."]


class ConnectionPool(Generic[T]):
    def __init__(self, driver: ConnectionDriver[T], size: int) -> None:
        if size < 1:
            raise ValueError("Connection pool size must be at least one")
        self._driver = driver
        self._size = size
        self._state = _State.NEW
        self._available: list[T] = []
        self._borrowed = 0
        self._condition = asyncio.Condition()
        self._lifecycle_lock = asyncio.Lock()

    async def initialize(self) -> None:
        async with self._lifecycle_lock:
            if self._state is _State.OPEN:
                return
            if self._state is not _State.NEW:
                raise ConnectionPoolUnavailableError("Connection pool is closed")
            opened: list[T] = []
            try:
                for _ in range(self._size):
                    opened.append(await self._open_connection())
            except BaseException as error:
                self._state = _State.CLOSED
                await _cleanup_after_failure(
                    complete_cleanup(self._close_connections(opened)), error,
                    "closing connections after initialization failed",
                )
                raise
            self._available = opened
            self._state = _State.OPEN

    async def _open_connection(self) -> T:
        opening = asyncio.ensure_future(self._driver.connect())
        try:
            return await asyncio.shield(opening)
        except asyncio.CancelledError as error:
            await _cleanup_after_failure(
                complete_cleanup(self._discard_opening(opening)), error,
                "discarding a connection after opening was cancelled",
            )
            raise

    async def _discard_opening(self, opening: asyncio.Future[T]) -> None:
        await asyncio.wait((opening,))
        if not opening.cancelled():
            await self._driver.close(opening.result())

    @asynccontextmanager
    async def get_connection(self) -> AsyncIterator[T]:
        async with self._condition:
            await self._condition.wait_for(
                lambda: self._state is not _State.OPEN or self._borrowed < self._size
            )
            if self._state is not _State.OPEN:
                raise ConnectionPoolUnavailableError("Connection pool is not open")
            self._borrowed += 1
            reserved = self._available[-1:]
            if reserved:
                self._available.pop()
        try:
            connection = reserved[0] if reserved else await self._open_connection()
        except BaseException as error:
            await _cleanup_after_failure(
                complete_cleanup(self._return_capacity()), error,
                "returning capacity after a connection open failed",
            )
            raise
        try:
            yield connection
        except BaseException as error:
            await _cleanup_after_failure(
                complete_cleanup(self._release(connection)), error,
                "releasing a connection after its lease failed",
            )
            raise
        else:
            await complete_cleanup(self._release(connection))

    async def _return_capacity(self) -> None:
        async with self._condition:
            self._borrowed -= 1
            self._condition.notify_all()

    async def _release(self, connection: T) -> None:
        try:
            try:
                await self._driver.reset(connection)
            except BaseException as error:
                await _cleanup_after_failure(
                    self._driver.close(connection), error,
                    "closing a connection after reset failed",
                )
                raise
            self._available.append(connection)
        finally:
            await self._return_capacity()

    async def close(self) -> None:
        await complete_cleanup(self._close())

    async def _close(self) -> None:
        async with self._lifecycle_lock:
            if self._state is _State.CLOSED:
                return
            async with self._condition:
                self._state = _State.CLOSING
                self._condition.notify_all()
                await self._condition.wait_for(lambda: self._borrowed == 0)
            connections, self._available = self._available, []
            try:
                await self._close_connections(connections)
            finally:
                self._state = _State.CLOSED

    async def _close_connections(self, connections: list[T]) -> None:
        results = await asyncio.gather(
            *(self._driver.close(connection) for connection in connections),
            return_exceptions=True,
        )
        failures = [result for result in results if isinstance(result, BaseException)]
        for failure in failures:
            if not _is_cleanup_failure(failure):
                raise failure
        if failures:
            raise failures[0]
