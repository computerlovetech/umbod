import asyncio
import json
import logging
from collections.abc import Callable
from io import StringIO
from threading import Event

import anyio
import httpx2
import pytest
from fastapi import FastAPI, Response

from umbod.core.access_logging import AccessLogTransformation, AccessObservation
from umbod.core.access_logging.models import TracedAccessCorrelation
from umbod.core.access_logging.adapters import with_access_logging
from umbod.core.access_logging.adapters.queued import AccessLogLoss, QueuedAccessLog, offload_access_log_write
from umbod.core.access_logging.adapters.stdout import StdoutAccessLogSink
from umbod.core.access_logging.models import AccessMethod, NoRequestBodySize, NoResponseStatus
from umbod.logging import OpenTelemetryJsonFormatter, _StdoutLogHandler


class PausingObserver:
    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.started = asyncio.Event()
        self.finished = asyncio.Event()
        self.release = Event()
        self.statuses: list[int | NoResponseStatus] = []

    def observe(self, observation: AccessObservation) -> None:
        self.statuses.append(observation.status_code)
        if observation.status_code == 201:
            self._loop.call_soon_threadsafe(self.started.set)
            if not self.release.wait(timeout=3):
                raise TimeoutError("Test did not release access log sink")
            self._loop.call_soon_threadsafe(self.finished.set)


def access_client(delivery: QueuedAccessLog) -> httpx2.AsyncClient:
    app = FastAPI()

    @app.get("/responses/{status}")
    async def respond(status: int) -> Response:
        return Response(status_code=status)

    observed = with_access_logging(app, app.routes, delivery)
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(observed), base_url="http://localhost")


@pytest.mark.asyncio
async def test_requests_finish_with_blocked_sink_and_full_queue() -> None:
    observer = PausingObserver()
    delivery = QueuedAccessLog(observer, offload=offload_access_log_write, capacity=2, drain_timeout=1)

    async with delivery.running(), access_client(delivery) as client:
        try:
            async with asyncio.timeout(1):
                assert (await client.get("/responses/201")).status_code == 201
                await observer.started.wait()
                for status in (202, 203, 204):
                    assert (await client.get(f"/responses/{status}")).status_code == status
            assert not observer.finished.is_set()
            assert delivery.loss_count(AccessLogLoss.QUEUE_FULL) == 1
        finally:
            observer.release.set()

    assert observer.statuses == [201, 202, 203]
    assert delivery.loss_count(AccessLogLoss.WRITE_FAILED) == 0


@pytest.mark.asyncio
async def test_failed_stdout_write_does_not_stop_later_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailsFirstWrite(StringIO):
        def __init__(self) -> None:
            super().__init__()
            self.attempts = 0

        def write(self, text: str) -> int:
            self.attempts += 1
            if self.attempts == 1:
                raise OSError("Private write failure")
            return super().write(text)

    output = FailsFirstWrite()
    handler = _StdoutLogHandler(output)
    handler.setFormatter(OpenTelemetryJsonFormatter("umbod"))
    logger = logging.getLogger("umbod.http.access")
    monkeypatch.setattr(logger, "handlers", [handler])
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(logger, "level", logging.INFO)
    delivery = QueuedAccessLog(
        AccessLogTransformation(StdoutAccessLogSink()), offload=offload_access_log_write, capacity=2, drain_timeout=1,
    )

    async with delivery.running(), access_client(delivery) as client:
        assert (await client.get("/responses/201")).status_code == 201
        assert (await client.get("/responses/202")).status_code == 202

    (line,) = output.getvalue().splitlines()
    assert json.loads(line)["attributes"]["http.response.status_code"] == 202
    assert delivery.loss_count(AccessLogLoss.WRITE_FAILED) == 1


@pytest.mark.asyncio
async def test_shutdown_counts_discarded_records_and_unconfirmed_write_separately() -> None:
    observer = PausingObserver()
    delivery = QueuedAccessLog(observer, offload=offload_access_log_write, capacity=2, drain_timeout=0.01)

    try:
        async with asyncio.timeout(1), delivery.running(), access_client(delivery) as client:
            assert (await client.get("/responses/201")).status_code == 201
            await observer.started.wait()
            assert (await client.get("/responses/202")).status_code == 202

        assert delivery.loss_count(AccessLogLoss.SHUTDOWN_DISCARDED) == 1
        assert delivery.loss_count(AccessLogLoss.WRITE_UNCONFIRMED) == 1
        assert not observer.finished.is_set()
    finally:
        observer.release.set()
        if observer.started.is_set():
            await asyncio.wait_for(observer.finished.wait(), timeout=1)

    assert observer.statuses == [201]


@pytest.mark.asyncio
async def test_shutdown_discards_offload_that_has_not_entered_sink() -> None:
    submitted = asyncio.Event()
    attempts: list[Callable[[], bool]] = []
    observer = PausingObserver()

    async def hold_offload(action: Callable[[], bool], _limiter: anyio.CapacityLimiter) -> bool:
        attempts.append(action)
        submitted.set()
        return await asyncio.Future[bool]()

    delivery = QueuedAccessLog(observer, offload=hold_offload, capacity=2, drain_timeout=0.01)
    async with asyncio.timeout(1), delivery.running(), access_client(delivery) as client:
        assert (await client.get("/responses/202")).status_code == 202
        await submitted.wait()

    assert delivery.loss_count(AccessLogLoss.SHUTDOWN_DISCARDED) == 1
    assert delivery.loss_count(AccessLogLoss.WRITE_UNCONFIRMED) == 0
    assert attempts[0]() is False
    assert observer.statuses == []


@pytest.mark.asyncio
async def test_zero_drain_budget_never_starts_queued_write() -> None:
    observer = PausingObserver()
    delivery = QueuedAccessLog(observer, offload=offload_access_log_write, capacity=2, drain_timeout=0)

    async with delivery.running():
        delivery.observe(AccessObservation(
            correlation=TracedAccessCorrelation(request_id="a" * 32, trace_id="b" * 32, span_id="c" * 16),
            method=AccessMethod.GET, route_template="/health", status_code=200, elapsed_ns=1,
            request_body_size=NoRequestBodySize.NOT_OBSERVED, client_disconnect_observed=False,
        ))

    assert delivery.loss_count(AccessLogLoss.SHUTDOWN_DISCARDED) == 1
    assert delivery.loss_count(AccessLogLoss.WRITE_UNCONFIRMED) == 0
    assert observer.statuses == []
