import asyncio
from unittest.mock import AsyncMock

import pytest

from tests.umbod.core.caching.support import (
    ControlledLoader,
    OwnedTasks,
    owned_tasks as owned_tasks,
    read_after_signalling,
    wait_for_signal,
)
from umbod.core.caching import AsyncRequestCache


@pytest.mark.asyncio
async def test_invalidate_forgets_only_selected_key(cache: AsyncRequestCache[str, object]) -> None:
    first = AsyncMock(return_value="old-first")
    second = AsyncMock(return_value="old-second")
    assert await cache.get_or_load("first", first) == "old-first"
    assert await cache.get_or_load("second", second) == "old-second"

    cache.invalidate("first")
    cache.invalidate("missing")

    refresh_first = AsyncMock(return_value="new-first")
    refresh_second = AsyncMock(return_value="new-second")
    assert await cache.get_or_load("second", refresh_second) == "old-second"
    assert await cache.get_or_load("first", refresh_first) == "new-first"
    first.assert_awaited_once_with()
    second.assert_awaited_once_with()
    refresh_first.assert_awaited_once_with()
    refresh_second.assert_not_awaited()


@pytest.mark.asyncio
async def test_clear_forgets_every_key_and_is_repeatable(cache: AsyncRequestCache[str, object]) -> None:
    first = AsyncMock(return_value="old-first")
    second = AsyncMock(return_value="old-second")
    assert await cache.get_or_load("first", first) == "old-first"
    assert await cache.get_or_load("second", second) == "old-second"

    cache.clear()
    cache.clear()

    refresh_first = AsyncMock(return_value="new-first")
    refresh_second = AsyncMock(return_value="new-second")
    assert await cache.get_or_load("first", refresh_first) == "new-first"
    assert await cache.get_or_load("second", refresh_second) == "new-second"
    first.assert_awaited_once_with()
    second.assert_awaited_once_with()
    refresh_first.assert_awaited_once_with()
    refresh_second.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidate_all", [False, True])
@pytest.mark.parametrize("old_load_fails", [False, True])
async def test_invalidated_inflight_load_cannot_replace_or_evict_new_result(
    cache: AsyncRequestCache[str, object], invalidate_all: bool, old_load_fails: bool,
    owned_tasks: OwnedTasks,
) -> None:
    gate = ControlledLoader("old")

    async def load_old() -> object:
        value = await gate()
        if old_load_fails:
            raise ValueError("old load failed")
        return value

    leader = owned_tasks.create(cache.get_or_load("key", load_old))
    await wait_for_signal(gate.started)
    entered = asyncio.Event()
    waiter = owned_tasks.create(read_after_signalling(cache, "key", AsyncMock(), entered))
    await wait_for_signal(entered)
    if invalidate_all:
        cache.clear()
    else:
        cache.invalidate("key")
    fresh = AsyncMock(return_value="fresh")
    assert await cache.get_or_load("key", fresh) == "fresh"
    assert not leader.done()
    assert not waiter.done()
    gate.release.set()
    results = await owned_tasks.results(leader, waiter, return_exceptions=True)
    if old_load_fails:
        assert all(isinstance(result, ValueError) for result in results)
    else:
        assert results == ["old", "old"]
    assert await cache.get_or_load("key", fresh) == "fresh"
    fresh.assert_awaited_once_with()
