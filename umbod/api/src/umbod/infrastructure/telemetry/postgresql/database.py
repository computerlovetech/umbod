import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Literal

from psycopg import AsyncConnection, Error, sql
from psycopg.rows import DictRow

from umbod.async_lifecycle import complete_cleanup
from umbod.core.activity.ports import CollectionReader
from umbod.core.telemetry.analytics import TelemetryAnalyticsReader, TelemetryAnalyticsUnavailable, TelemetryAnalyticsWriter
from umbod.infrastructure.persistence.postgresql.config import PostgreSQLConnectorStoreConfig
from umbod.infrastructure.persistence.postgresql.factories import create_postgresql_pool

from ..retention_logging import retention_signal_for
from ..retention_worker import ArchiveRetentionSchedule, ArchiveRetentionWorker
from .schema import ensure_schema, validate_schema


@asynccontextmanager
async def _operation() -> AsyncIterator[None]:
    try:
        yield
    except (Error, OSError, ValueError, TypeError, OverflowError, TimeoutError):
        raise TelemetryAnalyticsUnavailable("Telemetry analytics is unavailable") from None


class PostgreSQLAnalyticsRuntime:
    def __init__(
        self, store: PostgreSQLConnectorStoreConfig, retention_days: int, *,
        mode: Literal["server", "preview", "maintenance"],
        schedule: ArchiveRetentionSchedule,
    ) -> None:
        self._pool = create_postgresql_pool(store.dsn.get_secret_value())
        self._schema = store.schema
        self._search_path = sql.SQL("SET LOCAL search_path TO {}, pg_temp").format(sql.Identifier(store.schema))
        self._mode = mode
        self.retention_days = retention_days
        self._lock = asyncio.Lock()
        self._ready = False
        self._closed = False
        self._jobs: list[Callable[[], Awaitable[None]]] = []
        self._workers: list[asyncio.Task[None]] = []
        self._sweeper = ArchiveRetentionWorker(
            self._expire, retention_signal_for("PostgreSQL"), schedule,
            interval_seconds=3600, retry_seconds=60,
        )

    def register_background_job(self, job: Callable[[], Awaitable[None]]) -> None:
        if self._ready or self._closed or self._mode != "server":
            raise RuntimeError("Analytics jobs must be registered before server startup")
        self._jobs.append(job)

    @asynccontextmanager
    async def _transaction(self, *, snapshot: bool) -> AsyncIterator[AsyncConnection[DictRow]]:
        async with _operation(), self._pool.connection() as connection, connection.transaction():
            if snapshot:
                await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            elif self._mode == "preview":
                await connection.execute("SET TRANSACTION READ ONLY")
            await connection.execute(self._search_path)
            yield connection

    def connection(self) -> AbstractAsyncContextManager[AsyncConnection[DictRow]]:
        return self.transaction(snapshot=False)

    @asynccontextmanager
    async def transaction(self, *, snapshot: bool) -> AsyncIterator[AsyncConnection[DictRow]]:
        if not self._ready or self._closed:
            raise TelemetryAnalyticsUnavailable("Telemetry analytics is unavailable")
        async with self._transaction(snapshot=snapshot) as connection:
            yield connection

    async def ensure_ready(self) -> None:
        async with self._lock, _operation():
            if self._closed:
                raise TelemetryAnalyticsUnavailable("Telemetry analytics is unavailable")
            if self._ready:
                return
            await self._pool.open()
            await self._pool.wait(timeout=5)
            async with self._transaction(snapshot=False) as connection:
                cursor = await connection.execute("SELECT current_schema() AS name")
                if (await cursor.fetchone())["name"] != self._schema:
                    raise TelemetryAnalyticsUnavailable("Analytics schema is unavailable")
                if self._mode == "server":
                    await ensure_schema(connection)
                else:
                    await validate_schema(connection)
            if self._mode == "server":
                next_sweep = await self._sweeper.sweep_once()
                self._workers.append(asyncio.create_task(self._sweeper.run(next_sweep)))
                self._workers.extend(asyncio.create_task(job()) for job in self._jobs)
            self._ready = True

    async def _expire(self) -> None:
        while True:
            async with self._transaction(snapshot=False) as connection:
                cursor = await connection.execute(
                    """
                    DELETE FROM analytics_raw_batches WHERE id IN (
                        SELECT id FROM analytics_raw_batches
                        WHERE received_at_us <= (extract(epoch FROM statement_timestamp()) * 1000000)::bigint - %s
                        ORDER BY received_at_us, id LIMIT 500 FOR UPDATE SKIP LOCKED
                    )
                    """, (self.retention_days * 86_400_000_000,),
                )
                if cursor.rowcount < 500:
                    return

    async def shutdown(self) -> None:
        await complete_cleanup(self._shutdown())

    async def _shutdown(self) -> None:
        async with self._lock:
            self._closed = True
            for worker in self._workers:
                worker.cancel()
            await asyncio.gather(*self._workers, return_exceptions=True)
            await self._pool.close()

    def create_writer(self) -> TelemetryAnalyticsWriter:
        from .writer import PostgreSQLAnalyticsWriter

        return PostgreSQLAnalyticsWriter(self)

    def create_reader(self) -> TelemetryAnalyticsReader:
        from .reader import PostgreSQLAnalyticsReader

        return PostgreSQLAnalyticsReader(self)

    def create_collection_reader(self) -> CollectionReader:
        from .collection_reader import PostgreSQLCollectionReader

        return PostgreSQLCollectionReader(self)
