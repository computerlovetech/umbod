import asyncio
from unittest.mock import Mock

import pytest

from umbod.core.diagnostics import ApplicationFailure
from umbod.core.persistence import PersistenceBusyError
from umbod.core.signals import SignalPublisher
from umbod.mcp.connectors.downstream_mcp.discovery_scheduling import (
    ConnectorDiscoverySchedule,
    ConnectorDiscoveryScheduleOptions,
    PeriodicDiscoveryRunner,
)


def test_backoff_remains_capped_after_a_long_failure_streak() -> None:
    schedule = ConnectorDiscoverySchedule(
        ConnectorDiscoveryScheduleOptions(10, 0.25, 40), lambda: 100.0, lambda: 1.0,
    )
    for _ in range(1200):
        failures = schedule.record_failure("weather")

    assert failures == 1200
    assert not schedule.is_due("weather", 149.9)
    assert schedule.is_due("weather", 150.0)


@pytest.mark.asyncio
async def test_stop_wakes_idle_runner_without_another_sweep() -> None:
    refreshed = asyncio.Event()
    sweeps: list[bool] = []
    diagnostics = Mock(spec=SignalPublisher)

    async def list_ids() -> tuple[str, ...]:
        return ("connector",)

    async def refresh(ids: tuple[str, ...], force: bool) -> None:
        sweeps.append(force)
        refreshed.set()

    runner = PeriodicDiscoveryRunner(60, list_ids, refresh, diagnostics)
    task = asyncio.create_task(runner.run())
    try:
        await asyncio.wait_for(refreshed.wait(), timeout=1)
    finally:
        runner.stop()
        await asyncio.wait_for(task, timeout=1)

    assert sweeps == [True]
    diagnostics.send.assert_not_called()


@pytest.mark.asyncio
async def test_failed_diagnostic_is_counted_without_replacing_discovery_error() -> None:
    original = RuntimeError("listing failed")
    diagnostics = Mock(spec=SignalPublisher)
    diagnostics.send.side_effect = RuntimeError("publication failed")

    async def list_ids() -> tuple[str, ...]:
        raise original

    async def refresh(ids: tuple[str, ...], force: bool) -> None:
        pytest.fail("A failed listing must not run a sweep")

    runner = PeriodicDiscoveryRunner(60, list_ids, refresh, diagnostics)
    with pytest.raises(RuntimeError) as raised:
        await runner.run()

    assert raised.value is original
    assert runner.unreported_diagnostics == 1
    diagnostics.send.assert_called_once()


@pytest.mark.asyncio
async def test_failed_busy_diagnostic_does_not_prevent_recovery() -> None:
    diagnostics = Mock(spec=SignalPublisher)
    diagnostics.send.side_effect = ValueError("publication failed")
    sweeps: list[bool] = []
    attempts = 0

    async def list_ids() -> tuple[str, ...]:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise PersistenceBusyError("private persistence detail")
        return ("connector",)

    async def refresh(ids: tuple[str, ...], force: bool) -> None:
        sweeps.append(force)
        runner.stop()

    runner = PeriodicDiscoveryRunner(0, list_ids, refresh, diagnostics)
    await asyncio.wait_for(runner.run(), timeout=1)

    assert sweeps == [False]
    assert runner.unreported_diagnostics == 1
    diagnostics.send.assert_called_once()
    event: ApplicationFailure = diagnostics.send.call_args.args[0]
    assert dict(event.attributes)["discovery.reason"] == "persistence_busy"
    assert "private persistence detail" not in repr(event)


@pytest.mark.asyncio
async def test_cancellation_during_diagnostic_send_propagates() -> None:
    cancellation = asyncio.CancelledError()
    diagnostics = Mock(spec=SignalPublisher)
    diagnostics.send.side_effect = cancellation

    async def list_ids() -> tuple[str, ...]:
        raise PersistenceBusyError("listing busy")

    async def refresh(ids: tuple[str, ...], force: bool) -> None:
        pytest.fail("A failed listing must not run a sweep")

    runner = PeriodicDiscoveryRunner(60, list_ids, refresh, diagnostics)
    with pytest.raises(asyncio.CancelledError) as raised:
        await runner.run()

    assert raised.value is cancellation
    assert runner.unreported_diagnostics == 0
