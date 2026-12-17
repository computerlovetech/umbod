import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from functools import partial
from typing import Literal

from umbod.async_lifecycle import complete_cleanup
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.network.http import AsyncHttpClient
from umbod.core.persistence import Database
from umbod.core.signals import SignalPublisher
from umbod.infrastructure import OutboundHttpBackend, OutboundHttpClientFactory, OutboundHttpClientOptions
from umbod.logging import flush_logging

from .projection import RuntimeProjectionHealth, RuntimeProjectionSynchronizer
from .transport import McpHttpClientDisabled, McpMessagingAdapterFactory


INITIAL_RUNTIME_STATE_SYNC_TIMEOUT_SECONDS = 60.0


def projection_adapters(
    stack: AsyncExitStack, transport: Literal["http", "sql"], api_base_url: str, database: Database,
) -> McpMessagingAdapterFactory:
    if transport == "http" and api_base_url:
        client = _create_runtime_http_client()
        stack.push_async_callback(client.aclose)
        return McpMessagingAdapterFactory("http", api_base_url, database, client)
    effective_transport = "sql" if transport == "http" else transport
    return McpMessagingAdapterFactory(effective_transport, api_base_url, database, McpHttpClientDisabled.DISABLED)


async def bootstrap_projection(
    adapters: McpMessagingAdapterFactory, reconcile: Callable[[], Awaitable[None]], health: RuntimeProjectionHealth,
    application_failures: SignalPublisher[ApplicationFailure], timeout_seconds: float,
) -> RuntimeProjectionSynchronizer:
    synchronizer = RuntimeProjectionSynchronizer(
        adapters.create_projection_reader(), adapters.create_checkpoint_store(), reconcile, health,
        interval_seconds=1.0, batch_limit=100, application_failures=application_failures,
    )
    await asyncio.wait_for(synchronizer.bootstrap(), timeout=timeout_seconds)
    return synchronizer


def start_projection(stack: AsyncExitStack, synchronizer: RuntimeProjectionSynchronizer) -> None:
    task = asyncio.create_task(synchronizer.run())
    stack.push_async_exit(partial(_finish_runtime_projection_shutdown, synchronizer, task))


def _create_runtime_http_client() -> AsyncHttpClient:
    timeout = 10.0
    return OutboundHttpClientFactory(
        connect_timeout_seconds=timeout,
        read_timeout_seconds=timeout,
        write_timeout_seconds=timeout,
        pool_timeout_seconds=timeout,
        options=OutboundHttpClientOptions(
            use_environment_settings=True,
            follow_redirects=True,
            max_connections=100,
            max_idle_connections=20,
            idle_connection_timeout_seconds=5.0,
        ),
        backend=OutboundHttpBackend.HTTPX2,
    ).create()


async def _shutdown_runtime_projection(
    synchronizer: RuntimeProjectionSynchronizer, task: asyncio.Task[None],
) -> None:
    synchronizer.stop()
    cancelled_for_shutdown = task.cancelling() == 0 and task.cancel()
    try:
        await asyncio.wait((task,))
        if not (cancelled_for_shutdown and task.cancelled()):
            task.result()
    except BaseException as projection_error:
        try:
            flush_logging()
        except Exception as logging_error:
            if isinstance(projection_error, Exception):
                raise ExceptionGroup("Projection shutdown and log flushing failed", [projection_error, logging_error]) from None
            BaseException.add_note(projection_error, "Log flushing failed during projection shutdown.")
        raise
    else:
        flush_logging()


async def _finish_runtime_projection_shutdown(
    synchronizer: RuntimeProjectionSynchronizer, task: asyncio.Task[None],
    _error_type: object, active_error: object, _traceback: object,
) -> None:
    shutdown_error: Exception | asyncio.CancelledError | None = None
    failure_note = "Projection shutdown or log flushing did not complete during lifespan exit."

    async def settle() -> None:
        nonlocal shutdown_error
        try:
            await _shutdown_runtime_projection(synchronizer, task)
        except (Exception, asyncio.CancelledError) as error:
            shutdown_error = error

    try:
        await complete_cleanup(settle())
    except asyncio.CancelledError as cancellation:
        if shutdown_error is not None:
            BaseException.add_note(cancellation, failure_note)
        raise
    if shutdown_error is not None:
        if isinstance(active_error, BaseException) and not isinstance(active_error, Exception):
            BaseException.add_note(active_error, failure_note)
        else:
            raise shutdown_error
