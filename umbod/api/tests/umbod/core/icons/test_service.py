import asyncio
from collections.abc import Awaitable, Callable

import pytest

from tests.support.icons import InMemoryFaviconDiscoveryStrategy, InMemoryFaviconHttpClient
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.core.icons import (
    FaviconDiscovery,
    FaviconDiscoveryRequest,
    FaviconDiscoveryStrategy,
    FaviconDiscoveryTimedOut,
    FaviconFound,
    FaviconNotFound,
    StrategyFaviconDiscovery,
)
from umbod.core.icons.http_models import FaviconHttpResponse
from umbod.core.icons.web_strategies import OriginFaviconStrategy


class RecordingApplicationFailures:
    def __init__(self) -> None:
        self.events: list[ApplicationFailure] = []

    def send(self, event: ApplicationFailure) -> None:
        self.events.append(event)


class FunctionStrategy:
    def __init__(
        self,
        operation: Callable[
            [FaviconDiscoveryRequest], Awaitable[FaviconFound | FaviconNotFound]
        ],
    ) -> None:
        self._operation = operation

    async def discover(
        self, discovery_request: FaviconDiscoveryRequest
    ) -> FaviconFound | FaviconNotFound:
        return await self._operation(discovery_request)


class ControlledStrategy:
    def __init__(self, result: FaviconFound | FaviconNotFound) -> None:
        self.result = result
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cleaned = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def discover(
        self, discovery_request: FaviconDiscoveryRequest
    ) -> FaviconFound | FaviconNotFound:
        self.started.set()
        try:
            await self.release.wait()
            return self.result
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        finally:
            self.cleaned.set()


def discovery(
    batches: tuple[tuple[FaviconDiscoveryStrategy, ...], ...],
    failures: RecordingApplicationFailures | None = None,
) -> FaviconDiscovery:
    return StrategyFaviconDiscovery(
        batches=batches,
        strategy_timeout_seconds=10.0,
        overall_timeout_seconds=20.0,
        application_failures=failures if failures is not None else RecordingApplicationFailures(),
    )


@pytest.mark.asyncio
async def test_sequential_order_stops_at_first_hit(
    discovery_request: FaviconDiscoveryRequest, found: FaviconFound
) -> None:
    calls: list[str] = []

    def strategy(
        name: str, result: FaviconFound | FaviconNotFound
    ) -> FaviconDiscoveryStrategy:
        memory: FaviconDiscoveryStrategy = InMemoryFaviconDiscoveryStrategy(
            {str(discovery_request.endpoint_url): result}
        )

        async def discover_request(
            incoming: FaviconDiscoveryRequest,
        ) -> FaviconFound | FaviconNotFound:
            calls.append(name)
            return await memory.discover(incoming)

        return FunctionStrategy(discover_request)

    service = discovery(
        (
            (strategy("miss", FaviconNotFound()),),
            (strategy("hit", found),),
            (strategy("unused", found),),
        )
    )

    assert await service.discover(discovery_request) == found
    assert calls == ["miss", "hit"]


@pytest.mark.parametrize("batches", [(), ((),)])
@pytest.mark.asyncio
async def test_empty_configuration_returns_not_found(
    discovery_request: FaviconDiscoveryRequest,
    batches: tuple[tuple[FaviconDiscoveryStrategy, ...], ...],
) -> None:
    service = discovery(batches)

    assert await service.discover(discovery_request) == FaviconNotFound()


@pytest.mark.asyncio
async def test_all_misses_return_not_found(
    discovery_request: FaviconDiscoveryRequest,
) -> None:
    strategy: FaviconDiscoveryStrategy = InMemoryFaviconDiscoveryStrategy({})
    service = discovery(((strategy, strategy), (strategy,)))

    assert await service.discover(discovery_request) == FaviconNotFound()


@pytest.mark.asyncio
async def test_strategy_exception_isolated_without_publishing_secrets(
    discovery_request: FaviconDiscoveryRequest,
    found: FaviconFound,
) -> None:
    async def fail(incoming: FaviconDiscoveryRequest) -> FaviconFound | FaviconNotFound:
        raise RuntimeError(f"private-endpoint-secret: {incoming.endpoint_url}")

    fallback: FaviconDiscoveryStrategy = InMemoryFaviconDiscoveryStrategy(
        {str(discovery_request.endpoint_url): found}
    )
    failures = RecordingApplicationFailures()
    service = discovery(((FunctionStrategy(fail),), (fallback,)), failures)

    assert await service.discover(discovery_request) == found
    (event,) = failures.events
    assert event.kind is ApplicationFailureKind.FAVICON_DISCOVERY_STRATEGY
    assert dict(event.attributes)["exception.type"] == "RuntimeError"
    assert "private-endpoint-secret" not in event.model_dump_json()
    assert str(discovery_request.endpoint_url) not in event.model_dump_json()


@pytest.mark.asyncio
async def test_svg_with_unknown_encoding_does_not_skip_later_strategy(
    discovery_request: FaviconDiscoveryRequest, found: FaviconFound
) -> None:
    url = "https://connector.example/favicon.ico"
    response = FaviconHttpResponse(
        url=url,
        status=200,
        content_type="image/svg+xml",
        body=b'<?xml version="1.0" encoding="unrecognized-encoding"?><svg/>',
    )
    client = InMemoryFaviconHttpClient({url: response})
    fallback = InMemoryFaviconDiscoveryStrategy({str(discovery_request.endpoint_url): found})
    service = discovery(((OriginFaviconStrategy(client),), (fallback,)))

    assert await service.discover(discovery_request) == found


@pytest.mark.asyncio
async def test_strategy_timeout_awaits_cleanup_then_tries_next(
    discovery_request: FaviconDiscoveryRequest, found: FaviconFound
) -> None:
    blocked = ControlledStrategy(FaviconNotFound())
    fallback: FaviconDiscoveryStrategy = InMemoryFaviconDiscoveryStrategy(
        {str(discovery_request.endpoint_url): found}
    )
    service: FaviconDiscovery = StrategyFaviconDiscovery(
        batches=((blocked,), (fallback,)),
        strategy_timeout_seconds=0.01,
        overall_timeout_seconds=10.0,
        application_failures=RecordingApplicationFailures(),
    )

    assert await service.discover(discovery_request) == found
    assert blocked.cancelled.is_set()
    assert blocked.cleaned.is_set()


@pytest.mark.asyncio
async def test_concurrent_miss_does_not_beat_later_hit(
    discovery_request: FaviconDiscoveryRequest, found: FaviconFound
) -> None:
    hit = ControlledStrategy(found)
    missed = asyncio.Event()

    async def miss(incoming: FaviconDiscoveryRequest) -> FaviconFound | FaviconNotFound:
        await hit.started.wait()
        missed.set()
        return FaviconNotFound()

    service = discovery(((FunctionStrategy(miss), hit),))
    task = asyncio.create_task(service.discover(discovery_request))
    await missed.wait()
    assert not task.done()
    hit.release.set()

    assert await task == found


@pytest.mark.asyncio
async def test_later_batch_waits_for_all_previous_misses(
    discovery_request: FaviconDiscoveryRequest, found: FaviconFound
) -> None:
    first = ControlledStrategy(FaviconNotFound())
    second = ControlledStrategy(FaviconNotFound())
    later = ControlledStrategy(found)
    service = discovery(((first, second), (later,)))
    task = asyncio.create_task(service.discover(discovery_request))
    await asyncio.gather(first.started.wait(), second.started.wait())
    first.release.set()
    await first.cleaned.wait()
    assert not later.started.is_set()
    second.release.set()
    await later.started.wait()
    later.release.set()

    assert await task == found


@pytest.mark.asyncio
async def test_first_completed_hit_wins_and_awaits_loser_cleanup(
    discovery_request: FaviconDiscoveryRequest, found: FaviconFound
) -> None:
    loser = ControlledStrategy(found.model_copy(update={"strategy": "slow"}))
    winner = ControlledStrategy(found)
    service = discovery(((loser, winner),))
    task = asyncio.create_task(service.discover(discovery_request))
    await asyncio.gather(loser.started.wait(), winner.started.wait())
    winner.release.set()

    assert await task == found
    assert loser.cancelled.is_set()
    assert loser.cleaned.is_set()


@pytest.mark.asyncio
async def test_simultaneous_hits_resolve_in_configuration_order(
    discovery_request: FaviconDiscoveryRequest, found: FaviconFound
) -> None:
    first = ControlledStrategy(found)
    second = ControlledStrategy(found.model_copy(update={"strategy": "second"}))
    service = discovery(((first, second),))
    task = asyncio.create_task(service.discover(discovery_request))
    await asyncio.gather(first.started.wait(), second.started.wait())
    second.release.set()
    first.release.set()

    assert await task == found
    assert first.cleaned.is_set()
    assert second.cleaned.is_set()


@pytest.mark.asyncio
async def test_overall_deadline_cancels_and_awaits_all_strategies(
    discovery_request: FaviconDiscoveryRequest,
) -> None:
    strategies = (
        ControlledStrategy(FaviconNotFound()),
        ControlledStrategy(FaviconNotFound()),
    )
    service: FaviconDiscovery = StrategyFaviconDiscovery(
        batches=(strategies,),
        strategy_timeout_seconds=10.0,
        overall_timeout_seconds=0.01,
        application_failures=RecordingApplicationFailures(),
    )

    assert await service.discover(discovery_request) == FaviconDiscoveryTimedOut()
    assert all(strategy.cancelled.is_set() for strategy in strategies)
    assert all(strategy.cleaned.is_set() for strategy in strategies)


@pytest.mark.asyncio
async def test_caller_cancellation_propagates_after_all_cleanup(
    discovery_request: FaviconDiscoveryRequest,
) -> None:
    strategies = (
        ControlledStrategy(FaviconNotFound()),
        ControlledStrategy(FaviconNotFound()),
    )
    failures = RecordingApplicationFailures()
    service = discovery((strategies,), failures)
    task = asyncio.create_task(service.discover(discovery_request))
    await asyncio.gather(*(strategy.started.wait() for strategy in strategies))
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert all(strategy.cancelled.is_set() for strategy in strategies)
    assert all(strategy.cleaned.is_set() for strategy in strategies)
    assert failures.events == []


@pytest.mark.parametrize("completion", ["win", "deadline", "caller"])
@pytest.mark.asyncio
async def test_discovery_waits_for_asynchronous_cancellation_cleanup(
    discovery_request: FaviconDiscoveryRequest,
    found: FaviconFound,
    completion: str,
) -> None:
    started = asyncio.Event()
    cleanup_started = asyncio.Event()
    cleanup_release = asyncio.Event()
    cleanup_finished = asyncio.Event()

    async def blocked(
        incoming: FaviconDiscoveryRequest,
    ) -> FaviconFound | FaviconNotFound:
        started.set()
        try:
            await asyncio.Event().wait()
            return FaviconNotFound()
        finally:
            cleanup_started.set()
            await cleanup_release.wait()
            cleanup_finished.set()

    winner = ControlledStrategy(found)
    strategies: tuple[FaviconDiscoveryStrategy, ...] = (FunctionStrategy(blocked),)
    if completion == "win":
        strategies += (winner,)
    service: FaviconDiscovery = StrategyFaviconDiscovery(
        batches=(strategies,),
        strategy_timeout_seconds=10.0,
        overall_timeout_seconds=0.01 if completion == "deadline" else 20.0,
        application_failures=RecordingApplicationFailures(),
    )
    task = asyncio.create_task(service.discover(discovery_request))
    await started.wait()
    if completion == "win":
        await winner.started.wait()
        winner.release.set()
    elif completion == "caller":
        task.cancel()
    await cleanup_started.wait()
    assert not task.done()
    cleanup_release.set()

    if completion == "caller":
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        expected = found if completion == "win" else FaviconDiscoveryTimedOut()
        assert await task == expected
    assert cleanup_finished.is_set()


@pytest.mark.parametrize(
    "invalid", [0.0, -1.0, float("nan"), float("inf"), -float("inf")]
)
@pytest.mark.parametrize(
    "field", ["strategy_timeout_seconds", "overall_timeout_seconds"]
)
def test_timeouts_must_be_positive_and_finite(invalid: float, field: str) -> None:
    timeouts = {"strategy_timeout_seconds": 1.0, "overall_timeout_seconds": 1.0}
    timeouts[field] = invalid

    with pytest.raises(ValueError, match=field):
        StrategyFaviconDiscovery(batches=(), application_failures=RecordingApplicationFailures(), **timeouts)
