import asyncio
import json
import logging
import signal
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import FrozenInstanceError, replace
from io import StringIO
from typing import Optional

import httpx2
import pytest
import uvicorn
from fastapi import FastAPI, Request

from tests.support.generators import fail_before_yield
from umbod.hosting.transport import listeners as hosting
from umbod.hosting.transport.sockets import ListenerBindError
from umbod.hosting.transport.listeners import HttpListener, run_listeners, serve_listeners
from umbod.logging import OpenTelemetryJsonFormatter


@pytest.fixture
def addresses(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    captured: list[tuple[str, int]] = []
    bind = socket.socket.bind

    def capture(bound: socket.socket, address: tuple[str, int]) -> None:
        bind(bound, address)
        if address[1] == 0:
            captured.append(bound.getsockname())

    monkeypatch.setattr(socket.socket, "bind", capture)
    return captured


def _listener(name: str, app: FastAPI) -> HttpListener:
    return HttpListener(
        name=name, app=app, host="127.0.0.1", port=0, log_level="warning", access_log_enabled=False
    )


async def _response(
    addresses: list[tuple[str, int]], index: int, path: str
) -> httpx2.Response:
    async with asyncio.timeout(3):
        while True:
            if len(addresses) > index:
                host, port = addresses[index]
                async with httpx2.AsyncClient(trust_env=False) as client:
                    return await client.get(f"http://{host}:{port}{path}")
            await asyncio.sleep(0.01)


def _assert_released(addresses: list[tuple[str, int]]) -> None:
    for address in addresses:
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(address)


@asynccontextmanager
async def _running(
    listeners: tuple[HttpListener, ...],
) -> AsyncIterator[tuple[asyncio.Task[None], asyncio.Event]]:
    shutdown = asyncio.Event()
    task = asyncio.create_task(serve_listeners(listeners, shutdown))
    try:
        yield task, shutdown
    finally:
        shutdown.set()
        await asyncio.wait_for(task, 4)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_listener_only_emits_request_access_logs_when_enabled(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch, enabled: bool,
) -> None:
    output = StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(OpenTelemetryJsonFormatter("umbod"))
    for name in ("umbod.http.access", "uvicorn.access"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "handlers", [handler])
        monkeypatch.setattr(logger, "propagate", False)
        monkeypatch.setattr(logger, "level", logging.INFO)
    listener = HttpListener("api", FastAPI(), "127.0.0.1", 0, "info", enabled)

    async with _running((listener,)):
        assert (await _response(addresses, 0, "/private-path?secret=private-query")).status_code == 404

    if enabled:
        (serialized,) = output.getvalue().splitlines()
        record = json.loads(serialized)
        assert record["body"] == "HTTP request"
        assert record["severity_text"] == "INFO"
        assert record["attributes"].pop("http.server.duration_ms") >= 0
        assert len(record["attributes"].pop("request.id")) == 32
        assert len(record["trace_id"]) == 32
        assert len(record["span_id"]) == 16
        assert record["attributes"] == {
            "logger.name": "umbod.http.access",
            "event.name": "umbod.http.access",
            "http.request.method": "GET",
            "http.route": "unmatched",
            "http.response.status_code": 404,
            "http.client.disconnect_observed": False,
        }
        assert "private-path" not in serialized
        assert "private-query" not in serialized
    else:
        assert output.getvalue() == ""


def test_listener_is_immutable_data() -> None:
    listener = _listener("first", FastAPI())
    with pytest.raises(FrozenInstanceError):
        listener.port = 1234


@pytest.mark.asyncio
async def test_listener_lifespan_enters_and_exits_in_its_own_task_context(
    addresses: list[tuple[str, int]],
) -> None:
    context: ContextVar[str] = ContextVar("listener-context")
    completed: list[str] = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        token = context.set(app.title)
        owner = asyncio.current_task()
        try:
            yield
        finally:
            assert asyncio.current_task() is owner
            assert context.get() == app.title
            context.reset(token)
            completed.append(app.title)

    apps = tuple(FastAPI(title=name, lifespan=lifespan) for name in ("public", "admin"))
    async with _running(tuple(_listener(app.title, app) for app in apps)):
        for index in range(2):
            assert (await _response(addresses, index, "/missing")).status_code == 404
    assert set(completed) == {"public", "admin"}
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_listeners_keep_routes_separate_and_preserve_lifespan_state(
    addresses: list[tuple[str, int]],
) -> None:
    active: list[str] = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[dict[str, object]]:
        active.append(app.title)
        try:
            yield {"owner": app.title}
        finally:
            active.remove(app.title)

    first = FastAPI(title="first", lifespan=lifespan)
    second = FastAPI(title="second", lifespan=lifespan)

    @first.get("/first")
    @second.get("/second")
    async def identity(request: Request) -> dict[str, object]:
        original = request.state.owner
        request.state.owner = "request-local"
        return {"owner": original, "active": list(active)}

    async with _running((_listener("first", first), _listener("second", second))):
        for index, name in enumerate(("first", "second")):
            for _ in range(2):
                response = await _response(addresses, index, f"/{name}")
                assert response.json() == {"owner": name, "active": ["first", "second"]}
            other = "second" if index == 0 else "first"
            assert (await _response(addresses, index, f"/{other}")).status_code == 404
    assert active == []
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_readiness_waits_for_every_listener(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    release = asyncio.Event()
    starting = asyncio.Event()
    first_started = asyncio.Event()
    startup = uvicorn.Server.startup

    async def delayed_startup(
        server: uvicorn.Server, sockets: Optional[list[socket.socket]] = None
    ) -> None:
        assert sockets
        if sockets[0].getsockname() == addresses[1]:
            await asyncio.wait_for(first_started.wait(), 2)
            starting.set()
            await release.wait()
        await startup(server, sockets)
        first_started.set()

    monkeypatch.setattr(uvicorn.Server, "startup", delayed_startup)
    first = FastAPI(title="first")
    second = FastAPI(title="second")

    @first.get("/system/health")
    @first.get("/api/system/health")
    @first.get("/ready")
    @second.get("/ready")
    async def healthy() -> dict[str, bool]:
        return {"ready": True}

    async with _running((_listener("first", first), _listener("second", second))):
        try:
            await asyncio.wait_for(starting.wait(), 2)
            for path in ("/system/health", "/api/system/health", "/ready"):
                assert (await _response(addresses, 0, path)).status_code == 503
        finally:
            release.set()
        async with asyncio.timeout(3):
            while (await _response(addresses, 0, "/ready")).status_code != 200:
                await asyncio.sleep(0.01)
        assert (await _response(addresses, 1, "/ready")).status_code == 200
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_occupied_second_port_releases_first_and_sanitizes_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, int]] = []
    original_bind = socket.socket.bind

    def capture(bound: socket.socket, address: tuple[str, int]) -> None:
        original_bind(bound, address)
        captured.append(bound.getsockname())

    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        monkeypatch.setattr(socket.socket, "bind", capture)
        listeners = (
            _listener("first", FastAPI()),
            HttpListener(
                "second", FastAPI(), "127.0.0.1", occupied.getsockname()[1], "warning", False
            ),
        )
        with pytest.raises(ListenerBindError) as failure:
            await serve_listeners(listeners, asyncio.Event())
        address = f"127.0.0.1:{occupied.getsockname()[1]}"
        assert str(failure.value) == f"Cannot bind the second listener at {address}: address already in use."
        assert failure.value.__suppress_context__
        monkeypatch.setattr(socket.socket, "bind", original_bind)
        assert len(captured) == 1
        _assert_released(captured)


@pytest.mark.asyncio
async def test_lifespan_startup_failure_exits_previous_lifespan_and_releases_ports(
    addresses: list[tuple[str, int]],
) -> None:
    exited = asyncio.Event()

    @asynccontextmanager
    async def first_lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            exited.set()

    @asynccontextmanager
    async def failing_lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield fail_before_yield(RuntimeError("startup failed"))

    listeners = (
        replace(_listener("first", FastAPI(lifespan=first_lifespan)), access_log_enabled=True),
        _listener("second", FastAPI(lifespan=failing_lifespan)),
    )
    with pytest.raises(RuntimeError, match="startup failed"):
        await serve_listeners(listeners, asyncio.Event())
    assert exited.is_set()
    assert not any(task.get_name() == "http-access-log-writer" for task in asyncio.all_tasks())
    _assert_released(addresses)


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [False, True])
async def test_listener_exit_during_startup_stops_sibling(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch, raises: bool
) -> None:
    exit_server = asyncio.Event()
    serve = uvicorn.Server.serve

    async def interrupted_serve(
        server: uvicorn.Server, sockets: Optional[list[socket.socket]] = None
    ) -> None:
        assert sockets
        if sockets[0].getsockname() == addresses[1]:
            await exit_server.wait()
            if raises:
                raise RuntimeError("listener failed")
            return
        await serve(server, sockets)

    monkeypatch.setattr(uvicorn.Server, "serve", interrupted_serve)
    task = asyncio.create_task(
        serve_listeners(
            (
                _listener("first", FastAPI()),
                _listener("second", FastAPI(title="second")),
            ),
            asyncio.Event(),
        )
    )
    try:
        await _response(addresses, 0, "/missing")
        exit_server.set()
        with pytest.raises(RuntimeError, match=r"listener failed|stopped unexpectedly"):
            await asyncio.wait_for(task, 3)
    finally:
        exit_server.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_running_listener_exit_stops_sibling(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    exit_server = asyncio.Event()
    main_loop = uvicorn.Server.main_loop

    async def interrupted_main_loop(server: uvicorn.Server) -> None:
        if server.servers[0].sockets[0].getsockname() == addresses[1]:
            await exit_server.wait()
            return
        await main_loop(server)

    monkeypatch.setattr(uvicorn.Server, "main_loop", interrupted_main_loop)
    first = FastAPI()
    second = FastAPI(title="second")

    @first.get("/ready")
    async def ready() -> bool:
        return True

    task = asyncio.create_task(
        serve_listeners(
            (_listener("first", first), _listener("second", second)), asyncio.Event()
        )
    )
    try:
        async with asyncio.timeout(3):
            while (await _response(addresses, 0, "/ready")).status_code != 200:
                await asyncio.sleep(0.01)
        exit_server.set()
        with pytest.raises(RuntimeError, match="stopped unexpectedly"):
            await asyncio.wait_for(task, 3)
    finally:
        exit_server.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    _assert_released(addresses)


@pytest.mark.asyncio
@pytest.mark.parametrize("during_startup", [False, True])
async def test_cancellation_releases_ports_and_exits_lifespans(
    addresses: list[tuple[str, int]], during_startup: bool
) -> None:
    entered = asyncio.Event()
    exited = asyncio.Event()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        entered.set()
        try:
            if during_startup:
                await asyncio.Event().wait()
            yield
        finally:
            exited.set()

    task = asyncio.create_task(
        serve_listeners(
            (_listener("first", FastAPI(lifespan=lifespan)),), asyncio.Event()
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        if not during_startup:
            await _response(addresses, 0, "/missing")
        task.cancel("listener caller cancelled")
        with pytest.raises(asyncio.CancelledError, match="listener caller cancelled"):
            await asyncio.wait_for(task, 3)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert exited.is_set()
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_cancellation_during_shutdown_preserves_lifespan_failure_as_cause(
    addresses: list[tuple[str, int]],
) -> None:
    closing = asyncio.Event()
    release = asyncio.Event()
    shutdown = asyncio.Event()
    cleanup_error = LookupError("lifespan shutdown failed")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        closing.set()
        await release.wait()
        raise cleanup_error

    task = asyncio.create_task(
        hosting.serve_configured_listeners(
            (_listener("first", FastAPI(lifespan=lifespan)),),
            shutdown,
            listener_startup=replace(hosting.DEFAULT_LISTENER_STARTUP, on_ready=shutdown.set),
        )
    )
    try:
        await asyncio.wait_for(closing.wait(), 2)
        task.cancel("listener caller cancelled during shutdown")
        release.set()
        with pytest.raises(
            asyncio.CancelledError, match="listener caller cancelled during shutdown"
        ) as failure:
            await asyncio.wait_for(task, 2)
        assert failure.value.__cause__ is cleanup_error
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_repeated_cancellation_during_task_join_and_lifespan_close_releases_listener(
    addresses: list[tuple[str, int]],
) -> None:
    closing, finish_close, closed = (asyncio.Event() for _ in range(3))

    def fail_readiness() -> None:
        asyncio.get_running_loop().call_soon(task.cancel, "cancelled during join")
        raise LookupError("readiness callback failed")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        closing.set()
        await finish_close.wait()
        closed.set()

    task = asyncio.create_task(hosting.serve_configured_listeners(
        (_listener("first", FastAPI(lifespan=lifespan)),),
        asyncio.Event(),
        listener_startup=replace(hosting.DEFAULT_LISTENER_STARTUP, on_ready=fail_readiness),
    ))
    try:
        await asyncio.wait_for(closing.wait(), 2)
        task.cancel("cancelled again during close")
        await asyncio.sleep(0)
        assert not task.done()
        finish_close.set()
        with pytest.raises(asyncio.CancelledError, match="cancelled during join"):
            await asyncio.wait_for(task, 2)
        assert closed.is_set()
    finally:
        finish_close.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_shutdown_drains_requests_before_exiting_lifespan(
    addresses: list[tuple[str, int]],
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    exited = asyncio.Event()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            exited.set()

    app = FastAPI(lifespan=lifespan)

    @app.get("/slow")
    async def slow() -> dict[str, bool]:
        entered.set()
        await release.wait()
        return {"lifespan_active": not exited.is_set()}

    async with _running((_listener("first", app), _listener("second", FastAPI()))) as (
        task,
        shutdown,
    ):
        request = asyncio.create_task(_response(addresses, 0, "/slow"))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            shutdown.set()
            await asyncio.sleep(0.05)
            assert not exited.is_set()
            assert not task.done()
            release.set()
            assert (await request).json() == {"lifespan_active": True}
        finally:
            release.set()
            await asyncio.gather(request, return_exceptions=True)
    assert exited.is_set()
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_unresponsive_server_is_cancelled_and_releases_ports(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    cancelled = asyncio.Event()
    monkeypatch.setattr(hosting, "DRAIN_TIMEOUT", 0.01)

    async def unresponsive_main_loop(server: uvicorn.Server) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(uvicorn.Server, "main_loop", unresponsive_main_loop)
    async with _running((_listener("first", FastAPI()),)) as (_, shutdown):
        await _response(addresses, 0, "/missing")
        shutdown.set()
    assert cancelled.is_set()
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_blocked_lifespan_exits_time_out_and_every_lifespan_is_attempted(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hosting, "CLEANUP_TIMEOUT", 0.05)
    attempted: list[str] = []
    cancelled: list[str] = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            attempted.append(app.title)
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(app.title)

    shutdown = asyncio.Event()
    task = asyncio.create_task(
        serve_listeners(
            (
                _listener("first", FastAPI(title="first", lifespan=lifespan)),
                _listener("second", FastAPI(title="second", lifespan=lifespan)),
            ),
            shutdown,
        )
    )
    try:
        await _response(addresses, 0, "/missing")
        shutdown.set()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(task, 3)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert attempted == ["second", "first"]
    assert cancelled == attempted
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_blocked_request_cleanup_times_out_and_releases_ports(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hosting, "DRAIN_TIMEOUT", 0.01)
    monkeypatch.setattr(hosting, "CLEANUP_TIMEOUT", 0.05)
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    release_cleanup = asyncio.Event()
    cleanup_completed = asyncio.Event()

    async def unresponsive_main_loop(server: uvicorn.Server) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(uvicorn.Server, "main_loop", unresponsive_main_loop)
    app = FastAPI()

    @app.get("/blocked")
    async def blocked() -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
                await release_cleanup.wait()
                cleanup_completed.set()

    shutdown = asyncio.Event()
    task = asyncio.create_task(serve_listeners((_listener("first", app),), shutdown))
    request = asyncio.create_task(_response(addresses, 0, "/blocked"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        shutdown.set()
        with pytest.raises((TimeoutError, ExceptionGroup)):
            await asyncio.wait_for(task, 3)
        assert cancelled.is_set()
        assert not cleanup_completed.is_set()
        _assert_released(addresses)
    finally:
        release_cleanup.set()
        request.cancel()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, request, return_exceptions=True)
        await asyncio.wait_for(cleanup_completed.wait(), 1)


@pytest.mark.asyncio
async def test_lifespan_cancellation_cleanup_does_not_extend_deadline(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hosting, "CLEANUP_TIMEOUT", 0.05)
    cancelled = asyncio.Event()
    release = asyncio.Event()
    completed = asyncio.Event()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
                await release.wait()
                completed.set()

    shutdown = asyncio.Event()
    task = asyncio.create_task(
        serve_listeners((_listener("first", FastAPI(lifespan=lifespan)),), shutdown)
    )
    try:
        await _response(addresses, 0, "/missing")
        shutdown.set()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(task, 2)
        await asyncio.wait_for(cancelled.wait(), 1)
        assert not completed.is_set()
        _assert_released(addresses)
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.wait_for(completed.wait(), 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("close_failure", [None, OSError, RuntimeError])
async def test_shutdown_failure_closes_idle_connections_and_stops_sibling(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch, close_failure: type[Exception] | None
) -> None:
    monkeypatch.setattr(hosting, "CLEANUP_TIMEOUT", 0.1)
    shutdown_server = uvicorn.Server.shutdown
    shutdown_error = RuntimeError("shutdown failed")
    close_error = close_failure("failed to close listening socket") if close_failure else None
    exited: list[str] = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            exited.append(app.title)

    async def failing_shutdown(
        server: uvicorn.Server, sockets: list[socket.socket]
    ) -> None:
        if sockets[0].getsockname() != addresses[0]:
            await shutdown_server(server, sockets)
            return
        if close_error is not None:
            transport = server.servers[0]
            close_transport = transport.close

            def failing_close() -> None:
                close_transport()
                raise close_error

            monkeypatch.setattr(transport, "close", failing_close)
        raise shutdown_error

    monkeypatch.setattr(uvicorn.Server, "shutdown", failing_shutdown)
    shutdown = asyncio.Event()
    task = asyncio.create_task(
        serve_listeners(
            (
                _listener("first", FastAPI(title="first", lifespan=lifespan)),
                _listener("second", FastAPI(title="second", lifespan=lifespan)),
            ),
            shutdown,
        )
    )
    try:
        await _response(addresses, 0, "/missing")
        reader, writer = await asyncio.open_connection(*addresses[0])
        try:
            writer.write(b"GET /missing HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await writer.drain()
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 1)
            shutdown.set()
            with pytest.raises((RuntimeError, ExceptionGroup)) as failure:
                await asyncio.wait_for(task, 2)
            if close_error is not None:
                assert isinstance(failure.value, ExceptionGroup)
                assert failure.value.exceptions == (shutdown_error, close_error)
            else:
                assert failure.value is shutdown_error
            assert await asyncio.wait_for(reader.read(), 1)
        finally:
            writer.close()
            await writer.wait_closed()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert exited == ["second", "first"]
    _assert_released(addresses)


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_failure", [None, RuntimeError("transport wait failed")])
async def test_transport_wait_failure_still_waits_for_remaining_transports(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch, wait_failure: RuntimeError | None,
) -> None:
    monkeypatch.setattr(hosting, "CLEANUP_TIMEOUT", 0.05)
    shutdown_server = uvicorn.Server.shutdown
    completed: list[str] = []

    async def shutdown_with_transport_waiters(
        server: uvicorn.Server, sockets: list[socket.socket]
    ) -> None:
        title = "first" if sockets[0].getsockname() == addresses[0] else "second"
        await shutdown_server(server, sockets)
        transport = server.servers[0]
        wait_closed = transport.wait_closed

        async def record_wait_closed() -> None:
            try:
                if title == "first":
                    if wait_failure is not None:
                        raise wait_failure
                    await asyncio.Event().wait()
                await wait_closed()
            finally:
                completed.append(title)

        monkeypatch.setattr(transport, "wait_closed", record_wait_closed)

    monkeypatch.setattr(uvicorn.Server, "shutdown", shutdown_with_transport_waiters)
    listeners = tuple(_listener(title, FastAPI(title=title)) for title in ("first", "second"))
    shutdown = asyncio.Event()
    listener_startup = replace(hosting.DEFAULT_LISTENER_STARTUP, on_ready=shutdown.set)
    async with asyncio.timeout(2):
        with pytest.raises(TimeoutError if wait_failure is None else RuntimeError) as failure:
            await hosting.serve_configured_listeners(
                listeners, shutdown, listener_startup=listener_startup
            )
    if wait_failure is not None:
        assert failure.value is wait_failure
    assert completed == ["first", "second"]
    _assert_released(addresses)


def _gate_last_shutdown(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> tuple[asyncio.Event, asyncio.Event]:
    closing = asyncio.Event()
    release = asyncio.Event()
    shutdown_server = uvicorn.Server.shutdown

    async def delayed_shutdown(server: uvicorn.Server, sockets: list[socket.socket]) -> None:
        if sockets[0].getsockname() == addresses[-1]:
            closing.set()
            await release.wait()
        await shutdown_server(server, sockets)

    monkeypatch.setattr(uvicorn.Server, "shutdown", delayed_shutdown)
    return closing, release


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_internal_exit_signals_watchdog_before_awaiting_cleanup(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch, cancelled: bool
) -> None:
    closing, release = _gate_last_shutdown(addresses, monkeypatch)
    ready = asyncio.Event()
    fail = asyncio.Event()
    shutdown = asyncio.Event()
    main_loop = uvicorn.Server.main_loop
    loop_error = RuntimeError("listener failed")

    async def failing_main_loop(server: uvicorn.Server) -> None:
        if not cancelled and server.servers[0].sockets[0].getsockname() == addresses[0]:
            await fail.wait()
            raise loop_error
        await main_loop(server)

    monkeypatch.setattr(uvicorn.Server, "main_loop", failing_main_loop)
    listeners = (_listener("first", FastAPI()), _listener("second", FastAPI()))
    task = asyncio.create_task(
        hosting.serve_configured_listeners(
            listeners, shutdown,
            listener_startup=replace(hosting.DEFAULT_LISTENER_STARTUP, on_ready=ready.set),
        )
    )
    try:
        await asyncio.wait_for(ready.wait(), 2)
        if cancelled:
            task.cancel("listener caller cancelled")
        else:
            fail.set()
        await asyncio.wait_for(closing.wait(), 2)
        assert shutdown.is_set()
        assert not task.done()
        release.set()
        if cancelled:
            with pytest.raises(asyncio.CancelledError, match="listener caller cancelled"):
                await asyncio.wait_for(task, 2)
        else:
            with pytest.raises(RuntimeError, match="listener failed") as failure:
                await asyncio.wait_for(task, 2)
            assert failure.value is loop_error
    finally:
        release.set()
        fail.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_shutdown_rejects_readiness_before_servers_stop_accepting(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    closing, release = _gate_last_shutdown(addresses, monkeypatch)
    app = FastAPI()

    @app.get("/ready")
    async def ready() -> bool:
        return True

    async with _running((_listener("first", app),)) as (_, shutdown):
        try:
            async with asyncio.timeout(3):
                while (await _response(addresses, 0, "/ready")).status_code != 200:
                    await asyncio.sleep(0.01)
            shutdown.set()
            await asyncio.wait_for(closing.wait(), 2)
            assert (await _response(addresses, 0, "/ready")).status_code == 503
        finally:
            release.set()
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_startup_timeout_releases_ports(
    addresses: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hosting, "STARTUP_TIMEOUT", 0.05)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await asyncio.Event().wait()
        yield

    with pytest.raises(TimeoutError):
        await serve_listeners(
            (_listener("first", FastAPI(lifespan=lifespan)),), asyncio.Event()
        )
    _assert_released(addresses)


@pytest.mark.asyncio
async def test_signal_capture_covers_initialization_before_listeners_exist() -> None:
    shutdown = asyncio.Event()
    previous = signal.getsignal(signal.SIGINT)
    with hosting.capture_shutdown_signals(shutdown):
        signal.raise_signal(signal.SIGINT)
        await asyncio.wait_for(shutdown.wait(), 1)
    assert signal.getsignal(signal.SIGINT) == previous


def test_signal_capture_skips_worker_threads() -> None:
    def capture() -> bool:
        shutdown = asyncio.Event()
        with hosting.capture_shutdown_signals(shutdown):
            return not shutdown.is_set()

    async def worker() -> bool:
        return await asyncio.to_thread(capture)

    assert asyncio.run(worker())


@pytest.mark.parametrize("fails", [False, True])
def test_run_restores_signal_handlers(
    monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    previous = {
        signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)
    }

    async def stop(
        listeners: tuple[HttpListener, ...], shutdown_requested: asyncio.Event
    ) -> None:
        signal.raise_signal(signal.SIGTERM)
        await asyncio.wait_for(shutdown_requested.wait(), 1)
        if fails:
            raise RuntimeError("host failed")

    monkeypatch.setattr(hosting, "serve_listeners", stop)
    if fails:
        with pytest.raises(RuntimeError, match="host failed"):
            run_listeners((_listener("first", FastAPI()),))
    else:
        run_listeners((_listener("first", FastAPI()),))
    assert {signum: signal.getsignal(signum) for signum in previous} == previous
