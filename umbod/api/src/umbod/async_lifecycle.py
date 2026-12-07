import asyncio
from collections.abc import Awaitable

import anyio


async def complete_cleanup(operation: Awaitable[None]) -> None:
    task = asyncio.ensure_future(operation)
    cancellation: asyncio.CancelledError | None = None
    with anyio.CancelScope(shield=True):
        while True:
            try:
                await asyncio.shield(task)
                break
            except asyncio.CancelledError as error:
                if task.cancelled():
                    if cancellation is None:
                        raise
                    break
                if cancellation is None:
                    cancellation = error
    if cancellation is not None:
        raise cancellation
