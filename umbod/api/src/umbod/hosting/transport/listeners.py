import asyncio
import signal
import socket
import sys
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from functools import partial

import uvicorn
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from umbod.core.access_logging.adapters import create_access_log_delivery, with_access_logging
from umbod.hosting.transport.sockets import bind_listener

STARTUP_TIMEOUT = 30.0
DRAIN_TIMEOUT = 10.0
CLEANUP_TIMEOUT = 5.0
_READINESS_PATHS = frozenset({"/system/health", "/api/system/health", "/ready"})


@dataclass(frozen=True)
class HttpListener:
    name: str
    app: Starlette
    host: str
    port: int
    log_level: str
    access_log_enabled: bool

    def bind(self) -> socket.socket:
        return bind_listener(self.name, self.host, self.port, reuse_address=True)


def _ignore_ready() -> None:
    return None


@dataclass(frozen=True)
class ListenerStartup:
    bind: Callable[[HttpListener], socket.socket]
    on_ready: Callable[[], None]


DEFAULT_LISTENER_STARTUP = ListenerStartup(HttpListener.bind, _ignore_ready)


def _without_access_logging(app: ASGIApp) -> ASGIApp:
    return app


class _ListenerApp:
    def __init__(
        self,
        listener: HttpListener,
        state: Mapping[str, object],
        ready: asyncio.Event,
        shutdown_requested: asyncio.Event,
        observe: Callable[[ASGIApp], ASGIApp],
    ) -> None:
        self.app = listener.app
        self.state = state
        self.ready = ready
        self.shutdown_requested = shutdown_requested
        self._observed = observe(self._serve)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in {"http", "websocket"}:
            scope = dict(scope)
            scope["state"] = {**scope.get("state", {}), **self.state}
        await self._observed(scope, receive, send)

    async def _serve(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["path"] in _READINESS_PATHS
            and (not self.ready.is_set() or self.shutdown_requested.is_set())
        ):
            await Response(status_code=503)(scope, receive, send)
            return
        await self.app(scope, receive, send)


class _ListenerServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.listening = asyncio.Event()

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield

    async def startup(self, sockets: list[socket.socket]) -> None:
        await super().startup(sockets=sockets)
        if self.started:
            self.listening.set()


def _bind(
    listeners: tuple[HttpListener, ...], bind: Callable[[HttpListener], socket.socket]
) -> list[socket.socket]:
    with ExitStack() as stack:
        sockets = [stack.enter_context(bind(listener)) for listener in listeners]
        stack.pop_all()
    return sockets


async def _serve_server(server: _ListenerServer, bound: socket.socket) -> None:
    try:
        await server.serve(sockets=[bound])
    except SystemExit:
        raise RuntimeError("HTTP listener startup failed") from None


def _check_servers(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        if task.done():
            task.result()
            raise RuntimeError("HTTP listener stopped unexpectedly")


@asynccontextmanager
async def _bounded_lifespan(app: Starlette) -> AsyncIterator[Mapping[str, object]]:
    started: asyncio.Future[Mapping[str, object]] = asyncio.get_running_loop().create_future()
    stopping = asyncio.Event()

    async def run() -> None:
        try:
            async with app.router.lifespan_context(app) as state:
                if not started.done():
                    started.set_result(state or {})
                await stopping.wait()
        except BaseException as error:
            if not started.done():
                started.set_exception(error)
            raise

    task = asyncio.create_task(run())
    try:
        try:
            state = await started
        except BaseException:
            task.cancel()
            raise
        yield state
    finally:
        stopping.set()
        await _wait_cleanup(task)


def _consume_result(task: asyncio.Future[object]) -> None:
    if not task.cancelled():
        task.exception()


async def _wait_cleanup(operation: Awaitable[object]) -> None:
    task = asyncio.ensure_future(operation)
    try:
        async with asyncio.timeout(CLEANUP_TIMEOUT):
            await asyncio.shield(task)
    except BaseException:
        task.cancel()
        task.add_done_callback(_consume_result)
        raise


def _attempt_shutdown(operation: Callable[[], None], errors: list[Exception]) -> None:
    try:
        operation()
    except Exception as error:
        errors.append(error)


async def _finish_tasks(
    tasks: Sequence[asyncio.Task[object]], errors: list[Exception]
) -> None:
    if not tasks:
        return
    done, pending = await asyncio.wait(tasks, timeout=CLEANUP_TIMEOUT)
    for task in pending:
        task.cancel()
        task.add_done_callback(_consume_result)
    if pending:
        errors.append(
            TimeoutError("HTTP listener tasks did not stop before the cleanup deadline")
        )
    for task in done:
        if not task.cancelled():
            error = task.exception()
            if isinstance(error, Exception):
                errors.append(error)
            elif error is not None:
                raise error


class _ListenerHost:
    def __init__(
        self,
        listeners: tuple[HttpListener, ...],
        sockets: list[socket.socket],
        shutdown_requested: asyncio.Event,
    ) -> None:
        self.listeners = listeners
        self.sockets = sockets
        self.shutdown_requested = shutdown_requested
        self.stack = AsyncExitStack()
        self.ready = asyncio.Event()
        self.servers: list[_ListenerServer] = []
        self.tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        async with asyncio.timeout(STARTUP_TIMEOUT):
            for listener in self.listeners:
                state = await self.stack.enter_async_context(
                    _bounded_lifespan(listener.app)
                )
                observe = await self._access_log_wrapper(listener)
                server = _ListenerServer(
                    uvicorn.Config(
                        _ListenerApp(listener, state, self.ready, self.shutdown_requested, observe),
                        host=listener.host,
                        port=listener.port,
                        lifespan="off",
                        log_config=None,
                        access_log=False,
                        log_level=listener.log_level,
                        timeout_graceful_shutdown=DRAIN_TIMEOUT,
                    )
                )
                self.servers.append(server)
            self.tasks = [
                asyncio.create_task(_serve_server(server, bound))
                for server, bound in zip(self.servers, self.sockets, strict=True)
            ]
            for server in self.servers:
                listening = asyncio.create_task(server.listening.wait())
                try:
                    await asyncio.wait(
                        [listening, *self.tasks], return_when=asyncio.FIRST_COMPLETED
                    )
                    _check_servers(self.tasks)
                    await listening
                finally:
                    listening.cancel()
                    listening.add_done_callback(_consume_result)
            _check_servers(self.tasks)
            if not self.shutdown_requested.is_set():
                self.ready.set()

    async def _access_log_wrapper(self, listener: HttpListener) -> Callable[[ASGIApp], ASGIApp]:
        if not listener.access_log_enabled:
            return _without_access_logging
        delivery = create_access_log_delivery()
        await self.stack.enter_async_context(delivery.running())
        return partial(with_access_logging, routes=listener.app.routes, delivery=delivery)

    async def close(self) -> None:
        self.ready.clear()
        errors: list[Exception] = []
        for server in self.servers:
            server.should_exit = True
        try:
            if self.tasks:
                _, pending = await asyncio.wait(self.tasks, timeout=DRAIN_TIMEOUT + 1)
                for task in pending:
                    task.cancel()
                await _finish_tasks(self.tasks, errors)
            transports = [
                transport
                for server in self.servers
                for transport in getattr(server, "servers", [])
            ]
            for transport in transports:
                _attempt_shutdown(transport.close, errors)
            for server in self.servers:
                for connection in list(server.server_state.connections):
                    _attempt_shutdown(connection.shutdown, errors)
            request_tasks = [
                task for server in self.servers for task in server.server_state.tasks
            ]
            for task in request_tasks:
                task.cancel()
            await _finish_tasks(request_tasks, errors)
            for transport in transports:
                await _finish_tasks([asyncio.create_task(transport.wait_closed())], errors)
        finally:
            await self._close_resources(errors)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise ExceptionGroup("HTTP listener cleanup failed", errors)

    async def _close_resources(self, errors: list[Exception]) -> None:
        try:
            for bound in self.sockets:
                try:
                    bound.close()
                except OSError as error:
                    errors.append(error)
        finally:
            try:
                await self.stack.aclose()
            except Exception as error:
                errors.append(error)


async def serve_listeners(
    listeners: tuple[HttpListener, ...], shutdown_requested: asyncio.Event
) -> None:
    await serve_configured_listeners(listeners, shutdown_requested, listener_startup=DEFAULT_LISTENER_STARTUP)


async def serve_configured_listeners(
    listeners: tuple[HttpListener, ...],
    shutdown_requested: asyncio.Event,
    *,
    listener_startup: ListenerStartup,
) -> None:
    try:
        if not listeners:
            raise ValueError("At least one HTTP listener is required")
        host = _ListenerHost(listeners, _bind(listeners, listener_startup.bind), shutdown_requested)
    except BaseException:
        shutdown_requested.set()
        raise
    startup = asyncio.create_task(host.start())
    shutdown = asyncio.create_task(shutdown_requested.wait())
    try:
        await _serve_until_shutdown(host, startup, shutdown, listener_startup)
    finally:
        shutdown_requested.set()
        primary_error = sys.exception()
        host.ready.clear()
        startup.cancel()
        shutdown.cancel()
        cleanup = asyncio.create_task(_close_listener_host(host, [startup, shutdown]))
        caller_cancellation: asyncio.CancelledError | None = None
        try:
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError as cancellation:
                    if cleanup.cancelled():
                        raise
                    if caller_cancellation is None:
                        caller_cancellation = cancellation
            cleanup.result()
        except Exception as cleanup_error:
            failure = caller_cancellation if caller_cancellation is not None else primary_error
            if failure is None or failure is cleanup_error:
                raise
            raise failure from cleanup_error
        if caller_cancellation is not None:
            raise caller_cancellation


async def _serve_until_shutdown(
    host: _ListenerHost,
    startup: asyncio.Task[None],
    shutdown: asyncio.Task[bool],
    listener_startup: ListenerStartup,
) -> None:
    completed, _ = await asyncio.wait(
        [startup, shutdown],
        timeout=STARTUP_TIMEOUT,
        return_when=asyncio.FIRST_COMPLETED,
    )
    if not completed:
        raise TimeoutError("HTTP listeners did not start before the startup deadline")
    if startup.done():
        await startup
    if shutdown.done():
        return
    await startup
    if host.ready.is_set() and not host.shutdown_requested.is_set():
        listener_startup.on_ready()
    await asyncio.wait([shutdown, *host.tasks], return_when=asyncio.FIRST_COMPLETED)
    _check_servers(host.tasks)


async def _close_listener_host(
    host: _ListenerHost, tasks: Sequence[asyncio.Task[object]]
) -> None:
    errors: list[Exception] = []
    try:
        await _finish_tasks(tasks, errors)
    finally:
        await host.close()
    if errors:
        raise errors[0]


@contextmanager
def capture_shutdown_signals(shutdown_requested: asyncio.Event) -> Iterator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    loop = asyncio.get_running_loop()

    def request_shutdown(_signum: int, _frame: object) -> None:
        loop.call_soon_threadsafe(shutdown_requested.set)

    previous = {
        signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        for signum in previous:
            signal.signal(signum, request_shutdown)
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


async def _run(listeners: tuple[HttpListener, ...]) -> None:
    shutdown_requested = asyncio.Event()
    with capture_shutdown_signals(shutdown_requested):
        await serve_listeners(listeners, shutdown_requested)


def run_listeners(listeners: tuple[HttpListener, ...]) -> None:
    asyncio.run(_run(listeners))
