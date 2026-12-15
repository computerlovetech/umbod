from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from threading import Event

import aiosqlite

from umbod.async_lifecycle import complete_cleanup


async def _clear_progress_and_rollback(connection: aiosqlite.Connection, failed: bool) -> None:
    await connection.set_progress_handler(None, 0)
    if failed or connection.in_transaction:
        await connection.rollback()


@asynccontextmanager
async def interruptible_transaction(connection: aiosqlite.Connection) -> AsyncIterator[None]:
    cancelled = Event()
    try:
        await connection.set_progress_handler(cancelled.is_set, 1000)
        yield
    except BaseException:
        cancelled.set()
        raise
    finally:
        await complete_cleanup(_clear_progress_and_rollback(connection, cancelled.is_set()))
