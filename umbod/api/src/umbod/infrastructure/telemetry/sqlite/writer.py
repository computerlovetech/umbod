import aiosqlite

from umbod.core.telemetry.analytics import AnalyticsLogRecord, ArchivedLogWriteBatch, ArchivedSignalBatch, LogAppendBatch

from ..write_rows import UnlinkedLogRows, log_rows, raw_row, validate_batch
from .database import SqliteAnalyticsRuntime


class SqliteAnalyticsWriter:
    def __init__(self, runtime: SqliteAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def append_signal(self, batch: ArchivedSignalBatch) -> None:
        validated = validate_batch(batch)
        async with self._runtime.connection() as connection:
            await connection.execute("BEGIN")
            await _insert_raw_batch(connection, validated)
            await connection.commit()

    async def append_logs(self, batch: LogAppendBatch) -> None:
        validated = validate_batch(batch)
        async with self._runtime.connection() as connection:
            await connection.execute("BEGIN")
            batch_id = (
                await _insert_raw_batch(connection, validated)
                if isinstance(validated, ArchivedLogWriteBatch)
                else UnlinkedLogRows()
            )
            await insert_log_rows(connection, validated.records, batch_id)
            await connection.commit()


async def insert_log_rows(
    connection: aiosqlite.Connection, records: tuple[AnalyticsLogRecord, ...], link: int | UnlinkedLogRows,
) -> None:
    rows = log_rows(records, link)
    async with connection.executemany(
        "INSERT INTO analytics_logs "
        "(occurred_at_us, owner_id, source, event_name, severity, session_id, "
        "tool_name, activity_kind, outcome, normalization_json, raw_batch_id, raw_record_index) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    ) as cursor:
        if cursor.rowcount != len(rows):
            raise ValueError("Incomplete analytics writes")


async def _insert_raw_batch(
    connection: aiosqlite.Connection, batch: ArchivedLogWriteBatch | ArchivedSignalBatch,
) -> int:
    async with connection.execute(
        "INSERT INTO analytics_raw_batches "
        "(raw_payload, encoding, received_at_us, owner_id, signal, payload_sha256) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        raw_row(batch),
    ) as cursor:
        if cursor.rowcount != 1 or cursor.lastrowid is None:
            raise ValueError("Incomplete analytics archive write")
        return cursor.lastrowid
