import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack

import pytest
import pytest_asyncio

from umbod.mcp.messaging import RuntimeProjectionSynchronizer


@pytest.fixture
def paused_event_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    async def pause(_synchronizer: RuntimeProjectionSynchronizer) -> None:
        await asyncio.Future[None]()

    monkeypatch.setattr(RuntimeProjectionSynchronizer, 'run', pause)


@pytest_asyncio.fixture
async def runtime_resources() -> AsyncIterator[AsyncExitStack]:
    async with AsyncExitStack() as stack:
        yield stack
