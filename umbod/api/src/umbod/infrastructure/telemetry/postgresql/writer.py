from psycopg import AsyncConnection
from psycopg.rows import DictRow

from umbod.core.telemetry.analytics import AnalyticsLogRecord, ArchivedLogWriteBatch, ArchivedSignalBatch, LogAppendBatch

from ..write_rows import UnlinkedLogRows, log_rows, raw_row, validate_batch
from .database import PostgreSQLAnalyticsRuntime


class PostgreSQLAnalyticsWriter:
    def __init__(self, runtime: PostgreSQLAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def append_signal(self, batch: ArchivedSignalBatch) -> None:
        async with self._runtime.connection() as connection:
            await _insert_raw_batch(connection, validate_batch(batch))

    async def append_logs(self, batch: LogAppendBatch) -> None:
        validated = validate_batch(batch)
        async with self._runtime.connection() as connection:
            link = await _insert_raw_batch(connection, validated) if isinstance(validated, ArchivedLogWriteBatch) else UnlinkedLogRows()
            await insert_log_rows(connection, validated.records, link)


async def insert_log_rows(
    connection: AsyncConnection[DictRow], records: tuple[AnalyticsLogRecord, ...], batch_id: int | UnlinkedLogRows,
) -> None:
    if not records:
        return
    async with connection.cursor() as cursor:
        await cursor.executemany(
            "INSERT INTO analytics_logs (occurred_at_us, owner_id, source, event_name, severity, session_id, "
            "tool_name, activity_kind, outcome, normalization_json, raw_batch_id, raw_record_index) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            log_rows(records, batch_id),
        )
        if cursor.rowcount != len(records):
            raise ValueError("Incomplete analytics write")


async def _insert_raw_batch(
    connection: AsyncConnection[DictRow], batch: ArchivedLogWriteBatch | ArchivedSignalBatch,
) -> int:
    cursor = await connection.execute(
        "INSERT INTO analytics_raw_batches (raw_payload, encoding, received_at_us, owner_id, signal, payload_sha256) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id", raw_row(batch),
    )
    row = await cursor.fetchone()
    if row is None:
        raise ValueError("Incomplete analytics receipt")
    return row["id"]
