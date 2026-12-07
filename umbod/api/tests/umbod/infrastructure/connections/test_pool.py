import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TypeVar

import anyio
import pytest

from tests.umbod.infrastructure.connections.conftest import FakeConnectionDriver
from umbod.infrastructure.connections import (
    ConnectionPool,
    ConnectionPoolUnavailableError,
    ConnectionProvider,
)

T = TypeVar("T")
pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def running_task(
    operation: Coroutine[object, object, T], driver: FakeConnectionDriver
) -> AsyncIterator[asyncio.Task[T]]:
    task = asyncio.create_task(operation)
    try:
        yield task
    finally:
        driver.connect_allowed.set()
        driver.reset_allowed.set()
        driver.close_allowed.set()
        if not task.done():
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)


async def lease(provider: ConnectionProvider[object]) -> object:
    async with provider.get_connection() as connection:
        return connection


async def lease_when_started(
    provider: ConnectionProvider[object], started: asyncio.Event
) -> object:
    started.set()
    return await lease(provider)


@pytest.mark.parametrize("size", [0, -1])
async def test_invalid_capacity_is_rejected(
    driver: FakeConnectionDriver, size: int
) -> None:
    with pytest.raises(ValueError, match="at least one"):
        ConnectionPool(driver, size)


async def test_initialize_eagerly_opens_capacity_once(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    await provider.initialize()
    assert driver.connect_calls == 2
    assert len(driver.opened) == 2


async def test_shutdown_waits_for_initialization_to_finish(
    driver: FakeConnectionDriver,
) -> None:
    pool = ConnectionPool(driver, 2)
    driver.connect_allowed.clear()
    async with running_task(pool.initialize(), driver) as initializing:
        await asyncio.wait_for(driver.connect_started.wait(), 2)
        async with running_task(pool.close(), driver) as closing:
            await asyncio.sleep(0)
            assert not closing.done()
            assert driver.closed == []
            driver.connect_allowed.set()
            await asyncio.wait_for(initializing, 2)
            await asyncio.wait_for(closing, 2)
    assert len(driver.closed) == 2
    assert set(driver.closed) == set(driver.opened)


async def test_initialize_publishes_only_after_all_connections_open(
    driver: FakeConnectionDriver,
) -> None:
    pool = ConnectionPool(driver, 2)
    driver.connect_allowed.clear()
    async with running_task(pool.initialize(), driver) as initializing:
        await asyncio.wait_for(driver.connect_started.wait(), 2)
        with pytest.raises(ConnectionPoolUnavailableError):
            await lease(pool)
        driver.connect_allowed.set()
        await asyncio.wait_for(initializing, 2)
    await pool.close()


async def test_leases_are_exclusive_and_reused(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    async with provider.get_connection() as first:
        async with provider.get_connection() as second:
            assert first is not second
    assert await lease(provider) in (first, second)
    assert driver.connect_calls == 2
    assert len(driver.reset_connections) == 3


async def test_capacity_waiter_receives_released_connection(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    started = asyncio.Event()
    async with provider.get_connection():
        async with AsyncExitStack() as leases:
            released = await leases.enter_async_context(provider.get_connection())
            async with running_task(lease_when_started(provider, started), driver) as waiting:
                await asyncio.wait_for(started.wait(), 2)
                assert not waiting.done()
                await leases.aclose()
                assert await asyncio.wait_for(waiting, 2) is released


async def test_cancelled_waiter_does_not_lose_capacity(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    started = asyncio.Event()
    async with provider.get_connection():
        async with provider.get_connection():
            async with running_task(lease_when_started(provider, started), driver) as waiting:
                await asyncio.wait_for(started.wait(), 2)
                waiting.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(waiting, 2)
    async with asyncio.timeout(2):
        async with provider.get_connection() as first:
            async with provider.get_connection() as second:
                assert first is not second


async def test_reset_failure_discards_connection_and_replaces_lazily(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    async with provider.get_connection():
        driver.fail_reset = True
        with pytest.raises(RuntimeError, match="reset failed"):
            await lease(provider)
        driver.fail_reset = False
        assert len(driver.closed) == 1
        discarded = driver.closed[0]
        assert driver.connect_calls == 2
        replacement = await lease(provider)
        assert replacement is not discarded
        assert driver.connect_calls == 3


async def test_body_error_survives_reset_failure(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    class LeaseFailure(ValueError):
        @property
        def __dict__(self) -> dict[str, object]:
            raise AttributeError("Not exposed")

    driver.fail_reset = True
    primary = LeaseFailure("body failed")
    primary.add_note("Existing note.")
    with pytest.raises(ValueError, match="body failed") as raised:
        async with provider.get_connection():
            raise primary
    assert raised.value is primary
    assert primary.__notes__ == [
        "Existing note.",
        "Connection pool cleanup raised while releasing a connection after its lease failed.",
    ]
    driver.fail_reset = False
    assert len(driver.closed) == 1


async def test_cancelled_lease_survives_grouped_reset_failure(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object], monkeypatch: pytest.MonkeyPatch,
) -> None:
    acquired = asyncio.Event()
    reset = driver.reset

    async def reset_with_failures(connection: object) -> None:
        await reset(connection)
        raise BaseExceptionGroup(
            "reset failed", [RuntimeError("reset failed"), asyncio.CancelledError("reset cancelled")],
        )

    async def hold_lease() -> None:
        async with provider.get_connection():
            acquired.set()
            await asyncio.Future[None]()

    monkeypatch.setattr(driver, "reset", reset_with_failures)
    async with running_task(hold_lease(), driver) as holding:
        await asyncio.wait_for(acquired.wait(), 2)
        holding.cancel("lease cancelled")
        with pytest.raises(asyncio.CancelledError, match="lease cancelled") as raised:
            await asyncio.wait_for(holding, 2)

    assert driver.closed == driver.reset_connections
    assert len(driver.closed) == 1
    assert raised.value.__notes__ == [
        "Connection pool cleanup raised while releasing a connection after its lease failed.",
    ]


async def test_close_failure_after_reset_preserves_error_and_restores_capacity(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object],
) -> None:
    driver.fail_reset = True
    driver.fail_close = True
    with pytest.raises(RuntimeError, match="reset failed") as raised:
        await lease(provider)
    assert raised.value.__notes__ == ["Connection pool cleanup raised while closing a connection after reset failed."]
    assert len(driver.closed) == 1
    driver.fail_reset = False
    driver.fail_close = False
    async with asyncio.timeout(2):
        async with provider.get_connection() as first:
            async with provider.get_connection() as second:
                assert first is not second
                assert driver.closed[0] not in (first, second)


async def test_replacement_failure_returns_reserved_capacity(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    async with provider.get_connection():
        driver.fail_reset = True
        with pytest.raises(RuntimeError, match="reset failed"):
            await lease(provider)
        driver.fail_reset = False
        driver.fail_connect_at = 3
        with pytest.raises(RuntimeError, match="connect failed"):
            await lease(provider)
        driver.fail_connect_at = 0
        assert await asyncio.wait_for(lease(provider), 2) in driver.opened


async def test_repeated_cancellation_waits_for_reset_before_returning_capacity(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    driver.reset_allowed.clear()
    async with running_task(lease(provider), driver) as releasing:
        await asyncio.wait_for(driver.reset_started.wait(), 2)
        for _ in range(3):
            releasing.cancel()
            await asyncio.sleep(0)
            assert not releasing.done()
        driver.reset_allowed.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(releasing, 2)
    async with asyncio.timeout(2):
        async with provider.get_connection() as first:
            async with provider.get_connection() as second:
                assert first is not second


async def test_initialization_failure_closes_every_opened_connection(
    driver: FakeConnectionDriver,
) -> None:
    pool = ConnectionPool(driver, 3)
    driver.fail_connect_at = 3
    driver.fail_close = True
    with pytest.raises(RuntimeError, match="connect failed") as raised:
        await pool.initialize()
    assert raised.value.__notes__ == ["Connection pool cleanup raised while closing connections after initialization failed."]
    assert len(driver.closed) == 2
    assert set(driver.closed) == set(driver.opened)
    with pytest.raises(ConnectionPoolUnavailableError):
        await lease(pool)
    await pool.close()


async def test_initialization_cleanup_does_not_hide_fatal_close_failure(
    driver: FakeConnectionDriver, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = ConnectionPool(driver, 3)
    driver.fail_connect_at = 3
    fatal = BaseExceptionGroup(
        "shutdown", [RuntimeError("close failed"), BaseExceptionGroup("interrupt", [KeyboardInterrupt()])],
    )
    close = driver.close

    async def close_with_failure(connection: object) -> None:
        await close(connection)
        if connection is driver.opened[0]:
            raise RuntimeError("close failed")
        raise fatal

    monkeypatch.setattr(driver, "close", close_with_failure)
    with pytest.raises(BaseExceptionGroup) as raised:
        await pool.initialize()

    assert raised.value is fatal
    assert set(driver.closed) == set(driver.opened)


@pytest.mark.parametrize("pause_connect_at", [1, 2])
@pytest.mark.parametrize("close_fails", [False, True])
async def test_cancelled_initialization_closes_late_connection(
    driver: FakeConnectionDriver, pause_connect_at: int, close_fails: bool,
) -> None:
    pool = ConnectionPool(driver, 2)
    driver.fail_close = close_fails
    driver.pause_connect_at = pause_connect_at
    driver.connect_allowed.clear()
    async with running_task(pool.initialize(), driver) as initializing:
        await asyncio.wait_for(driver.connect_started.wait(), 2)
        initializing.cancel()
        await asyncio.sleep(0)
        initializing.cancel()
        driver.connect_allowed.set()
        with pytest.raises(asyncio.CancelledError) as raised:
            await asyncio.wait_for(initializing, 2)
    notes = getattr(raised.value, "__notes__", [])
    if close_fails:
        assert "Connection pool cleanup raised while discarding a connection after opening was cancelled." in notes
    assert len(driver.opened) == pause_connect_at
    assert set(driver.closed) == set(driver.opened)
    with pytest.raises(ConnectionPoolUnavailableError):
        await pool.initialize()
    await pool.close()


async def test_cancelled_replacement_closes_late_connection_and_returns_capacity(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    async with provider.get_connection():
        driver.fail_reset = True
        with pytest.raises(RuntimeError, match="reset failed"):
            await lease(provider)
        driver.fail_reset = False
        driver.connect_started.clear()
        driver.connect_allowed.clear()
        async with running_task(lease(provider), driver) as opening:
            await asyncio.wait_for(driver.connect_started.wait(), 2)
            opening.cancel()
            await asyncio.sleep(0)
            opening.cancel()
            driver.connect_allowed.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(opening, 2)
        assert driver.opened[-1] in driver.closed
        replacement = await asyncio.wait_for(lease(provider), 2)
        assert replacement not in driver.closed


async def test_close_drains_active_leases_and_rejects_blocked_waiters(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    acquired = asyncio.Event()
    release = asyncio.Event()
    started = asyncio.Event()

    async def hold_capacity() -> None:
        async with provider.get_connection():
            async with provider.get_connection():
                acquired.set()
                await release.wait()

    async with running_task(hold_capacity(), driver):
        await asyncio.wait_for(acquired.wait(), 2)
        async with running_task(lease_when_started(provider, started), driver) as waiting:
            await asyncio.wait_for(started.wait(), 2)
            async with running_task(provider.close(), driver) as closing:
                with pytest.raises(ConnectionPoolUnavailableError):
                    await asyncio.wait_for(waiting, 2)
                assert not closing.done()
                assert driver.closed == []
                release.set()
                await asyncio.wait_for(closing, 2)
    assert set(driver.closed) == set(driver.opened)


async def test_repeated_cancellation_during_shutdown_finishes_all_closes(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    driver.close_allowed.clear()
    async with running_task(provider.close(), driver) as closing:
        await asyncio.wait_for(driver.close_started.wait(), 2)
        for _ in range(3):
            closing.cancel()
            await asyncio.sleep(0)
            assert not closing.done()
        driver.close_allowed.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(closing, 2)
    assert set(driver.closed) == set(driver.opened)
    await provider.close()
    assert len(driver.closed) == 2


async def test_close_failure_still_closes_all_connections_and_is_idempotent(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    driver.fail_close = True
    with pytest.raises(RuntimeError, match="close failed"):
        await provider.close()
    assert len(driver.closed) == 2
    await provider.close()
    assert len(driver.closed) == 2


async def test_concurrent_close_is_idempotent(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    await asyncio.wait_for(asyncio.gather(provider.close(), provider.close()), 2)
    assert len(driver.closed) == 2
    with pytest.raises(ConnectionPoolUnavailableError):
        await lease(provider)


async def test_uninitialized_and_closed_pool_reject_leases(
    driver: FakeConnectionDriver,
) -> None:
    pool = ConnectionPool(driver, 1)
    with pytest.raises(ConnectionPoolUnavailableError):
        await lease(pool)
    await pool.close()
    with pytest.raises(ConnectionPoolUnavailableError):
        await lease(pool)
    with pytest.raises(ConnectionPoolUnavailableError):
        await pool.initialize()
    assert driver.connect_calls == 0


async def test_anyio_level_cancellation_completes_release(
    driver: FakeConnectionDriver, provider: ConnectionProvider[object]
) -> None:
    with anyio.CancelScope() as scope:
        async with provider.get_connection():
            scope.cancel()
            await anyio.lowlevel.checkpoint()
    assert len(driver.reset_connections) == 1
    async with asyncio.timeout(2):
        async with provider.get_connection() as first:
            async with provider.get_connection() as second:
                assert first is not second
