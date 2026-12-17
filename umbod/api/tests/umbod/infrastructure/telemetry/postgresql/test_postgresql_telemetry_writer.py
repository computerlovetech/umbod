from datetime import UTC, datetime
from typing import Literal

import pytest
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest

from umbod.core.telemetry.adapters.otlp_normalization import normalize_archived_logs
from umbod.core.telemetry.analytics import ArchivedLogWriteBatch, OwnedLog, TelemetryAnalyticsUnavailable
from umbod.core.telemetry.analytics.replay import ReplayBatch
from umbod.core.telemetry.analytics.write_models import LogArchiveSource
from umbod.infrastructure import create_log_archive_replay
from umbod.infrastructure.telemetry.postgresql.database import PostgreSQLAnalyticsRuntime

pytestmark = pytest.mark.asyncio


def _logs(encoding: Literal["json", "protobuf"]) -> ArchivedLogWriteBatch:
    if encoding == "json":
        payload = br'{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"eventName":"a\u0000b"},{"eventName":"ok"}]}]}]}'
    else:
        request = ExportLogsServiceRequest()
        records = request.resource_logs.add().scope_logs.add().log_records
        records.add(event_name="a\x00b")
        records.add(event_name="ok")
        payload = request.SerializeToString()
    source = LogArchiveSource(
        raw_payload=payload, encoding=encoding, received_at=datetime.now(UTC), owner=OwnedLog(kind="owned", owner_id="alice"),
    )
    return ArchivedLogWriteBatch(**source.model_dump(), records=normalize_archived_logs(source).records)


@pytest.mark.parametrize("encoding", ["json", "protobuf"])
async def test_nul_dimensions_are_missing_on_ingest_and_replay_without_changing_the_archive(
    pg_runtime: PostgreSQLAnalyticsRuntime, encoding: Literal["json", "protobuf"],
) -> None:
    logs = _logs(encoding)
    await pg_runtime.create_writer().append_logs(logs)
    for replay in (False, True):
        if replay:
            await create_log_archive_replay(pg_runtime).apply(ReplayBatch(batch_id=1))
        async with pg_runtime.connection() as connection:
            cursor = await connection.execute(
                "SELECT event_name, raw_payload FROM analytics_logs JOIN analytics_raw_batches "
                "ON raw_batch_id = id ORDER BY raw_record_index"
            )
            assert await cursor.fetchall() == [
                {"event_name": None, "raw_payload": logs.raw_payload},
                {"event_name": "ok", "raw_payload": logs.raw_payload},
            ]


async def test_log_write_failure_rolls_back_receipt_and_sibling_records(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    async with pg_runtime.connection() as connection:
        await connection.execute("ALTER TABLE analytics_logs ADD CHECK (event_name <> 'ok')")
    with pytest.raises(TelemetryAnalyticsUnavailable, match=r"^Telemetry analytics is unavailable$"):
        await pg_runtime.create_writer().append_logs(_logs("json"))
    async with pg_runtime.connection() as connection:
        cursor = await connection.execute("SELECT 1 FROM analytics_logs UNION ALL SELECT 1 FROM analytics_raw_batches")
        assert await cursor.fetchall() == []
