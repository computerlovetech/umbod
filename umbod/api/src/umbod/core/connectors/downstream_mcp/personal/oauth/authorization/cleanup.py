import asyncio
from collections.abc import Awaitable, Callable

import anyio

from ..diagnostics import OAuthCleanupOperation, PersonalOAuthFailureObserver


CLEANUP_TIMEOUT_SECONDS = 5.0


async def settle_failed_attempt(
    cleanup: Callable[[], Awaitable[None]], primary: BaseException, connector_id: str,
    operation: OAuthCleanupOperation, failures: PersonalOAuthFailureObserver,
    *, timeout_seconds: float,
) -> None:
    async def run_cleanup() -> None:
        await cleanup()

    task = asyncio.create_task(run_cleanup())
    clock = asyncio.get_running_loop().time
    deadline = clock() + timeout_seconds
    cancellation: asyncio.CancelledError | None = None
    with anyio.CancelScope(shield=True):
        while not task.done() and clock() < deadline:
            try:
                await asyncio.wait((task,), timeout=max(0, deadline - clock()))
            except asyncio.CancelledError as error:
                cancellation = error
        if not _completed(task):
            _report_cleanup_failure(primary, connector_id, operation, failures)
    if cancellation is not None and isinstance(primary, Exception):
        raise cancellation


def _completed(task: asyncio.Task[None]) -> bool:
    if not task.done():
        task.add_done_callback(_observe_timed_out_cleanup)
        task.cancel()
        return False
    if task.cancelled():
        return False
    failure = task.exception()
    if failure is not None and not isinstance(failure, Exception):
        raise failure
    return failure is None


def _observe_timed_out_cleanup(task: asyncio.Task[None]) -> None:
    if not task.cancelled():
        failure = task.exception()
        if failure is not None and not isinstance(failure, Exception):
            raise failure


def _report_cleanup_failure(
    primary: BaseException, connector_id: str, operation: OAuthCleanupOperation, failures: PersonalOAuthFailureObserver,
) -> None:
    try:
        failures.report_cleanup(connector_id, operation)
    except Exception:  # nosemgrep: python.no-catch-all
        attributes = BaseException.__dict__["__dict__"].__get__(primary)
        notes = attributes.get("__notes__")
        message = f"Personal OAuth attempt cleanup diagnostic could not be published ({operation.value})"
        if isinstance(notes, list):
            list.append(notes, message)
        else:
            attributes["__notes__"] = [message]
