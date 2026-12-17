import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import aiosqlite

from umbod.config.app import AppConfig
from umbod.core.telemetry.adapters.otlp_normalization import normalize_archived_logs
from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable
from umbod.core.telemetry.analytics.backfill import LogArchiveBackfillStore
from umbod.core.telemetry.analytics.replay import LogArchiveReplay

from .composition import analytics_protected_paths
from .retention_worker import ASYNCIO_ARCHIVE_RETENTION_SCHEDULE
from .sqlite.backfill import SqliteLogArchiveBackfill, open_existing_analytics
from .sqlite.replay import SqliteReplayArchive
from .sqlite.retention import archive_cutoff_us, utc_now


if TYPE_CHECKING:
    from .postgresql.database import PostgreSQLAnalyticsRuntime


@asynccontextmanager
async def _open_postgresql(
    config: AppConfig, *, apply: bool,
) -> AsyncIterator["PostgreSQLAnalyticsRuntime"]:
    from .postgresql.database import PostgreSQLAnalyticsRuntime

    if config.connector_store.type != "postgresql":
        raise TelemetryAnalyticsUnavailable("Cluster analytics requires PostgreSQL")
    runtime = PostgreSQLAnalyticsRuntime(
        config.connector_store, config.telemetry_analytics.raw_archive_retention_days,
        mode="maintenance" if apply else "preview", schedule=ASYNCIO_ARCHIVE_RETENTION_SCHEDULE,
    )
    try:
        await runtime.ensure_ready()
        yield runtime
    finally:
        await runtime.shutdown()


async def retry_telemetry_projection(config: AppConfig, receipt_id: int) -> bool:
    from .sqlite.projection_store import retry_failed_projection

    settings = config.telemetry_analytics
    if not settings.raw_archive_all_signals:
        raise TelemetryAnalyticsUnavailable("Telemetry processing is disabled")
    if config.runtime.deployment_mode == "cluster":
        from .postgresql.projection_store import PostgreSQLProjectionStore

        async with _open_postgresql(config, apply=True) as runtime:
            return await PostgreSQLProjectionStore(runtime).retry(receipt_id)
    async with open_existing_analytics(Path(settings.sqlite_path), analytics_protected_paths(config), "rw") as writer:
        try:
            await writer.execute("BEGIN IMMEDIATE")
            cutoff = archive_cutoff_us(utc_now(), settings.raw_archive_retention_days)
            changed = await retry_failed_projection(writer, receipt_id, cutoff)
            await writer.commit()
            return changed
        except (sqlite3.Error, OverflowError):
            raise TelemetryAnalyticsUnavailable("Projection retry is unavailable") from None


@asynccontextmanager
async def create_log_archive_backfill(config: AppConfig, *, apply: bool) -> AsyncIterator[LogArchiveBackfillStore]:
    settings = config.telemetry_analytics
    if not settings.enabled:
        raise TelemetryAnalyticsUnavailable("Telemetry analytics is disabled")
    if config.runtime.deployment_mode == "cluster":
        from .postgresql.backfill import PostgreSQLLogArchiveBackfill
        from .replay_composition import create_log_archive_replay

        async with _open_postgresql(config, apply=apply) as runtime:
            yield PostgreSQLLogArchiveBackfill(runtime, create_log_archive_replay(runtime))
        return
    path = Path(settings.sqlite_path)
    protected_paths = analytics_protected_paths(config)

    def cutoff_us() -> int:
        return archive_cutoff_us(utc_now(), settings.raw_archive_retention_days)

    async with open_existing_analytics(path, protected_paths, "ro") as reader:
        @asynccontextmanager
        async def read_connection() -> AsyncIterator[aiosqlite.Connection]:
            yield reader

        @asynccontextmanager
        async def write_connection() -> AsyncIterator[aiosqlite.Connection]:
            if not apply:
                raise TelemetryAnalyticsUnavailable("Telemetry archive backfill is read-only")
            async with open_existing_analytics(path, protected_paths, "rw") as writer:
                yield writer

        archive = SqliteReplayArchive(read_connection, write_connection, cutoff_us)
        replay = LogArchiveReplay(archive, normalize_archived_logs)
        yield SqliteLogArchiveBackfill(reader, cutoff_us, replay)
