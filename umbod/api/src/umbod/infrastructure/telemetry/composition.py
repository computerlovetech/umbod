import asyncio
from pathlib import Path

from umbod.config.app import AppConfig
from umbod.config.defaults import TELEMETRY_ANALYTICS_RAW_ARCHIVE_RETENTION_DAYS
from umbod.config.telemetry import TelemetryAppConfig
from umbod.core.telemetry.analytics import (
    ArchivedLogWriteBatch,
    ArchivedSignalBatch,
    LogAppendBatch,
    LogCountQuery,
    LogCountResult,
    TelemetryAnalyticsReader,
    TelemetryAnalyticsRuntime,
    TelemetryAnalyticsUnavailable,
    TelemetryAnalyticsWriter,
)

from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import ReportProjection

from .retention_logging import create_archive_retention_signal
from .retention_worker import (
    ASYNCIO_ARCHIVE_RETENTION_SCHEDULE,
    ArchiveRetentionSchedule,
)


class DisabledTelemetryAnalyticsRuntime:
    async def ensure_ready(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    def create_reader(self) -> TelemetryAnalyticsReader:
        return self

    def create_writer(self) -> TelemetryAnalyticsWriter:
        return self

    async def append_signal(self, batch: ArchivedSignalBatch) -> None:
        del batch
        raise TelemetryAnalyticsUnavailable("Telemetry analytics is disabled")

    async def append_logs(self, batch: LogAppendBatch) -> None:
        if isinstance(batch, ArchivedLogWriteBatch):
            raise TelemetryAnalyticsUnavailable("Telemetry analytics is disabled")

    async def projection(self, owner: OwnerScope, watermark: int) -> ReportProjection:
        del owner, watermark
        raise TelemetryAnalyticsUnavailable("Telemetry analytics is disabled")

    async def count_logs(self, query: LogCountQuery) -> LogCountResult:
        del query
        raise TelemetryAnalyticsUnavailable("Telemetry analytics is disabled")


def create_configured_analytics_runtime(config: AppConfig | TelemetryAppConfig) -> TelemetryAnalyticsRuntime:
    return create_configured_analytics_runtime_with_schedule(config, ASYNCIO_ARCHIVE_RETENTION_SCHEDULE)


def create_configured_analytics_runtime_with_schedule(
    config: AppConfig | TelemetryAppConfig,
    retention_schedule: ArchiveRetentionSchedule,
) -> TelemetryAnalyticsRuntime:
    if not config.telemetry_analytics.enabled:
        return create_disabled_analytics_runtime()
    if config.runtime.deployment_mode == "cluster":
        from .postgresql.database import PostgreSQLAnalyticsRuntime
        from .postgresql.projection_store import PostgreSQLProjectionStore

        if config.connector_store.type != "postgresql":
            raise TelemetryAnalyticsUnavailable("Cluster analytics requires PostgreSQL")
        runtime = PostgreSQLAnalyticsRuntime(
            config.connector_store, config.telemetry_analytics.raw_archive_retention_days,
            mode="server", schedule=retention_schedule,
        )
        store = PostgreSQLProjectionStore(runtime)
    else:
        from .sqlite.database import SqliteAnalyticsRuntime
        from .sqlite.projection_store import SqliteProjectionStore
        from .sqlite.retention import utc_now

        runtime = SqliteAnalyticsRuntime.with_retention_schedule(
            Path(config.telemetry_analytics.sqlite_path),
            analytics_protected_paths(config),
            config.telemetry_analytics.raw_archive_retention_days,
            utc_now,
            retention_events=create_archive_retention_signal(),
            retention_schedule=retention_schedule,
        )
        store = SqliteProjectionStore(runtime, utc_now)
    if config.telemetry_analytics.raw_archive_all_signals:
        from umbod.core.telemetry.processing import ReceiptProcessor

        from .projection_logging import create_projection_failure_signal
        from .projection_worker import ProjectionWorker, project_in_thread

        processor = ReceiptProcessor(store, project_in_thread)
        worker = ProjectionWorker(processor, create_projection_failure_signal(), asyncio.sleep)
        runtime.register_background_job(worker.run)
    return runtime


def analytics_protected_paths(config: AppConfig | TelemetryAppConfig) -> tuple[Path, ...]:
    if not isinstance(config, AppConfig) or config.connector_store.type != "sqlite":
        return ()
    application_path = config.connector_store.sqlite_path
    if application_path == ":memory:":
        return ()
    if (
        not application_path.strip()
        or application_path.strip().lower().startswith("file:")
        or "\x00" in application_path
    ):
        raise ValueError("Analytics cannot protect an unsafe application database path")
    return (Path(application_path),)


def create_disabled_analytics_runtime() -> TelemetryAnalyticsRuntime:
    return DisabledTelemetryAnalyticsRuntime()


def create_sqlite_analytics_runtime(
    database_path: Path, protected_paths: tuple[Path, ...]
) -> TelemetryAnalyticsRuntime:
    return create_sqlite_analytics_runtime_with_schedule(
        database_path, protected_paths, ASYNCIO_ARCHIVE_RETENTION_SCHEDULE,
    )


def create_sqlite_analytics_runtime_with_schedule(
    database_path: Path,
    protected_paths: tuple[Path, ...],
    retention_schedule: ArchiveRetentionSchedule,
) -> TelemetryAnalyticsRuntime:
    from .sqlite.database import SqliteAnalyticsRuntime
    from .sqlite.retention import utc_now

    return SqliteAnalyticsRuntime.with_retention_schedule(
        database_path,
        protected_paths,
        TELEMETRY_ANALYTICS_RAW_ARCHIVE_RETENTION_DAYS,
        utc_now,
        retention_events=create_archive_retention_signal(),
        retention_schedule=retention_schedule,
    )
