import json
from datetime import UTC, datetime
from pathlib import Path
from re import fullmatch

import pytest

from umbod.core.telemetry.adapters.otlp_normalization import normalize_analytics_logs
from umbod.core.telemetry.analytics import OwnedLog
from umbod.core.telemetry.genai import Activity, Disposition, Harness, Kind, Outcome
from umbod.core.telemetry.normalization import LegacyProducerEvidence, NormalizedLogRecord
from umbod.core.telemetry.normalization.mapping import normalize_log
from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import LATEST
from umbod.infrastructure.telemetry.normalized_activity import normalized_activity
from umbod.infrastructure.telemetry.retention_logging import create_archive_retention_signal
from umbod.infrastructure.telemetry.sqlite.database import SqliteAnalyticsRuntime


def _record(name: str) -> NormalizedLogRecord:
    fixture = Path(__file__).parents[2] / "rest" / "telemetry" / "fixtures" / name
    payload = json.loads(fixture.read_text())["payload"]
    log = payload["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    log["body"] = {"stringValue": "secret prompt"}
    log["attributes"].extend([
        {"key": "conversation.id", "value": {"stringValue": "conversation-1"}},
        {"key": "prompt.id", "value": {"stringValue": "private-prompt-id"}},
    ])
    batch = normalize_analytics_logs(
        payload, datetime(2026, 1, 1, tzinfo=UTC), OwnedLog(kind="owned", owner_id="alice"),
    )
    return NormalizedLogRecord.model_validate(batch.records[0].normalization)


def test_model_usage_without_instance_is_preserved_but_not_merged() -> None:
    payload = _record("claude_model_request.json").model_dump_json()
    first = normalized_activity("alice", payload, 0)
    second = normalized_activity("alice", payload, 1)
    assert isinstance(first, Activity) and isinstance(second, Activity)
    assert first == normalized_activity("alice", payload, 0)
    assert first.id != second.id
    assert first.evidence.receipt_id != second.evidence.receipt_id
    assert fullmatch("[0-9a-f]{64}", first.evidence.receipt_id)
    assert first.evidence.instance == ""
    assert first.evidence.harness == Harness("claude", "Claude Code", "cli", "2.1.300")
    assert first.time_basis == "receipt"
    assert first.fact.kind == Kind.MODEL_REQUEST
    assert first.fact.usage.total_tokens == 190
    assert ("umbod.diagnostic", "ambiguous_identity") in first.fact.dimensions
    assert ("umbod.cost.amount", "0.0025") in first.fact.dimensions
    for secret in ("secret prompt", "private-prompt-id", "server-request", "client-request"):
        assert secret not in repr(first)


@pytest.mark.parametrize("legacy", [False, True])
def test_tool_span_reuses_operation_only_within_owner(legacy: bool) -> None:
    record = _record("codex_tool_result.json")
    payload = record.model_dump_json()
    if legacy:
        evidence = LegacyProducerEvidence.model_validate({
            **record.evidence.model_dump(exclude={"fields"}), "schema_version": 1,
        })
        payload = normalize_log(record.source, record.timestamps, evidence).model_dump_json()
    first = normalized_activity("alice", payload, 0)
    repeated = normalized_activity("alice", payload, 1)
    other = normalized_activity("bob", payload, 0)
    assert isinstance(first, Activity) and isinstance(repeated, Activity) and isinstance(other, Activity)
    assert first.id == repeated.id != other.id
    assert first.evidence.harness == Harness("codex", "Codex", "exec", "fixture-build")
    assert first.event_ns == 1001
    assert first.duration_ns == 12_000_000
    assert first.fact.kind == Kind.EXECUTE_TOOL
    assert first.fact.outcome == Outcome.ERROR
    assert ("gen_ai.tool.name", "apply_patch") in first.fact.dimensions
    assert ("umbod.diagnostic", "ambiguous_identity") not in first.fact.dimensions
    assert ("umbod.outcome.authority", "explicit") in first.fact.dimensions


@pytest.mark.asyncio
async def test_busy_log_history_does_not_hide_recent_activity(tmp_path: Path) -> None:
    runtime = SqliteAnalyticsRuntime(tmp_path / "history.sqlite3", (), retention_events=create_archive_retention_signal())
    unrelated = (Path(__file__).parents[3] / "support" / "normalized_log_v1.json").read_text()
    tool = _record("codex_tool_result.json").model_dump_json()
    insert = "INSERT INTO analytics_logs (occurred_at_us, owner_id, normalization_json) VALUES (1, 'alice', ?)"
    try:
        await runtime.ensure_ready()
        async with runtime.connection() as connection:
            await connection.executemany(insert, [(unrelated,)] * 10_001)
            await connection.execute(insert, (tool,))
            await connection.commit()
        projection = await runtime.create_reader().projection(OwnerScope(owner_id="alice"), LATEST)
        activity, = projection.activities
        assert activity.fact.kind is Kind.EXECUTE_TOOL
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_identical_legacy_logs_keep_owner_local_duplicate_ids(tmp_path: Path) -> None:
    runtime = SqliteAnalyticsRuntime(tmp_path / "history.sqlite3", (), retention_events=create_archive_retention_signal())
    payload = _record("claude_model_request.json").model_dump_json()
    try:
        await runtime.ensure_ready()
        async with runtime.connection() as connection:
            await connection.executemany(
                "INSERT INTO analytics_logs (occurred_at_us, owner_id, normalization_json) VALUES (1, ?, ?)",
                [(owner, payload) for owner in ("alice", "bob", None, "alice")],
            )
            await connection.commit()
        reader = runtime.create_reader()
        admin = await reader.projection(OwnerScope(owner_id="alice", all_owned=True), LATEST)
        assert len(admin.activities) == 3
        for owner in ("alice", "bob"):
            personal = await reader.projection(OwnerScope(owner_id=owner), LATEST)
            assert personal.activities == tuple(item for item in admin.activities if item.evidence.owner == owner)
    finally:
        await runtime.shutdown()


def test_unmapped_legacy_event_stays_unmapped() -> None:
    payload = (Path(__file__).parents[3] / "support" / "normalized_log_v1.json").read_text()
    assert normalized_activity("alice", payload, 0) is Disposition.UNMAPPED


@pytest.mark.parametrize("payload", ["not json", "null", '{"schema_version":3}', '{"prompt":"secret"}'])
def test_invalid_normalization_returns_only_failure(payload: str) -> None:
    assert normalized_activity("alice", payload, 0) is Disposition.FAILED
