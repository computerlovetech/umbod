import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import Enum, auto

import typer

from umbod.async_lifecycle import complete_cleanup
from umbod.config import AppConfig, load_app_config
from umbod.core.agent_behaviour.retention import create_diagnostic_retention
from umbod.core.cleanup import CleanupJob, CleanupRunner
from umbod.core.diagnostics import (
    ApplicationFailure, ApplicationFailureKind, NoFailureContext, report_application_failure,
)
from umbod.core.persistence import PersistenceRuntime
from umbod.core.signals import SignalPublisher
from umbod.core.usage.retention import UsageRetention
from umbod.core.usage.store import DatabaseUsageStore
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.logging import configure_logging, create_application_failure_signal, flush_logging


def utc_now() -> datetime:
    return datetime.now(UTC)


def create_cleanup_jobs(config: AppConfig, runtime: PersistenceRuntime) -> tuple[CleanupJob, ...]:
    return (
        UsageRetention(DatabaseUsageStore(runtime.database), config.personal_usage.retention_days, utc_now),
        create_diagnostic_retention(runtime.database),
    )


class _CleanupFailureBoundary:
    def __init__(self, failures: SignalPublisher[ApplicationFailure]) -> None:
        self._failures = failures
        self.failed = False

    @contextmanager
    def record_failure(self) -> Iterator[None]:
        try:
            yield
        except Exception as error:
            self.failed = True
            report_application_failure(
                self._failures, ApplicationFailureKind.CLEANUP_INVOCATION, error, NoFailureContext(),
            )


async def _shutdown_runtime(runtime: PersistenceRuntime, boundary: _CleanupFailureBoundary) -> None:
    with boundary.record_failure():
        await runtime.shutdown()


async def run_cleanup(
    config: AppConfig, runtime: PersistenceRuntime,
    application_failures: SignalPublisher[ApplicationFailure],
) -> bool:
    boundary = _CleanupFailureBoundary(application_failures)
    succeeded = False
    cancelled = False
    try:
        with boundary.record_failure():
            await runtime.readiness.ensure_ready()
            succeeded = await CleanupRunner(
                create_cleanup_jobs(config, runtime), config.cleanup.job_timeout_seconds, application_failures,
            ).run()
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        try:
            await complete_cleanup(_shutdown_runtime(runtime, boundary))
        except asyncio.CancelledError:
            if not cancelled:
                raise
    return succeeded and not boundary.failed


class _CleanupOutcome(Enum):
    COMPLETE = auto()
    JOBS_FAILED = auto()
    INVOCATION_FAILED = auto()
    NON_DURABLE_STORE = auto()


def _cleanup_configured_store(failures: SignalPublisher[ApplicationFailure]) -> _CleanupOutcome:
    with _CleanupFailureBoundary(failures).record_failure():
        config = load_app_config(".env")
        configure_logging(config.runtime.app_name, config.runtime.log_level)
        store = config.connector_store
        if not store.is_durable:
            return _CleanupOutcome.NON_DURABLE_STORE
        runtime = ConfiguredPersistenceRuntimeProvider(store).create()
        succeeded = asyncio.run(run_cleanup(config, runtime, failures))
        return _CleanupOutcome.COMPLETE if succeeded else _CleanupOutcome.JOBS_FAILED
    return _CleanupOutcome.INVOCATION_FAILED


def cleanup() -> None:
    configure_logging("umbod-cleanup", "INFO")
    failures = create_application_failure_signal()
    try:
        outcome = _cleanup_configured_store(failures)
        if outcome is _CleanupOutcome.NON_DURABLE_STORE:
            typer.echo("Cleanup requires persistent storage; it cannot clean server memory.", err=True)
            raise typer.Exit(code=2)
        if outcome is _CleanupOutcome.INVOCATION_FAILED:
            typer.echo("Cleanup failed. Check configuration and sanitized diagnostics.", err=True)
            raise typer.Exit(code=1)
    finally:
        flush_logging()
    if outcome is _CleanupOutcome.JOBS_FAILED:
        typer.echo("Cleanup finished with failed jobs. Check sanitized diagnostics.", err=True)
        raise typer.Exit(code=1)
    typer.echo("Cleanup complete.")
