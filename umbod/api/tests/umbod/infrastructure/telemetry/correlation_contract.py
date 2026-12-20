import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.adapters.otlp_normalization import normalize_archived_logs
from umbod.core.telemetry.analytics import ArchivedLogWriteBatch, ArchivedSignalBatch, OwnedLog, TelemetryAnalyticsReader, TelemetryAnalyticsWriter, UnownedLog
from umbod.core.telemetry.analytics.write_models import LogArchiveSource
from umbod.core.telemetry.processing import Claim, ProjectionStore
from umbod.core.telemetry.genai import UNAVAILABLE
from umbod.core.telemetry.reporting import Filters, OwnerScope, Selection, Window
from umbod.core.telemetry.reporting.projection import LATEST
from umbod.core.telemetry.reporting.usage_query import usage_query
from umbod.infrastructure.telemetry.projection import project_receipt

_LOG = TelemetrySignal.LOGS
_SPAN = TelemetrySignal.TRACES
ORDERS = ((_LOG, _SPAN), (_SPAN, _LOG), (_LOG, _SPAN, _LOG, _SPAN))
FACTS = "SELECT activity_id, activity_json FROM analytics_activity_facts"
LINKS = "SELECT receipt_id, position, signal, activity_id FROM analytics_projection_evidence ORDER BY receipt_id"

_RESOURCE = {"attributes": [
    {"key": "service.name", "value": {"stringValue": "codex_exec"}},
    {"key": "service.instance.id", "value": {"stringValue": "instance-a"}},
]}
_IDS = {"traceId": "a" * 32, "spanId": "b" * 16}
_START = 1_750_000_000_000_000_000
_DURATION = 42_000_000
_RECORD = {
    **_IDS,
    "eventName": "codex.tool_result",
    "timeUnixNano": str(_START + _DURATION),
    "attributes": [
        {"key": "tool_name", "value": {"stringValue": "read"}},
        {"key": "success", "value": {"boolValue": False}},
    ],
}
_OPERATION = {
    **_IDS,
    "name": "execute_tool read",
    "startTimeUnixNano": str(_START),
    "endTimeUnixNano": str(_START + _DURATION),
    "status": {"code": 1},
    "attributes": [
        {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
        {"key": "umbod.activity.outcome", "value": {"stringValue": "ignored"}},
        {"key": "gen_ai.tool.name", "value": {"stringValue": "read"}},
    ],
}


async def assert_late_alias_usage(
    writer: TelemetryAnalyticsWriter, store: ProjectionStore, reader: TelemetryAnalyticsReader,
) -> None:
    start = datetime.fromtimestamp(_START // 10**9, UTC)
    selection = Selection(
        owner=OwnerScope(owner_id="alice"), filters=Filters(),
        window=Window(start=start, end=start + timedelta(seconds=1)),
    )
    for request in ("", "request", "other-request"):
        attributes = [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
            {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "7"}},
            {"key": "gen_ai.conversation.id", "value": {"stringValue": "conversation"}},
        ]
        if request:
            attributes.append({"key": "request.id", "value": {"stringValue": request}})
        operation = {**_OPERATION, "name": "chat", "attributes": attributes}
        spans = {"resource": _RESOURCE, "scopeSpans": [{"spans": [operation]}]}
        await writer.append_signal(ArchivedSignalBatch(
            signal=_SPAN, raw_payload=json.dumps({"resourceSpans": [spans]}).encode(),
            encoding="json", received_at=datetime.now(UTC), owner=OwnedLog(kind="owned", owner_id="alice"),
        ))
        claim = await store.claim()
        assert isinstance(claim, Claim)
        assert await store.complete(claim, project_receipt(claim.receipt))
        projection = await reader.projection(selection.owner, LATEST)
        report = usage_query(selection, projection.activities, projection.points)
        assert report.input_tokens.value == (14 if request == "other-request" else 7)
    other = selection.model_copy(update={"owner": OwnerScope(owner_id="bob")})
    foreign = await reader.projection(other.owner, LATEST)
    assert not foreign.activities and not foreign.points
    assert usage_query(other, foreign.activities, foreign.points).input_tokens.value is UNAVAILABLE


async def assert_owned_projection(
    writer: TelemetryAnalyticsWriter, store: ProjectionStore, reader: TelemetryAnalyticsReader,
) -> None:
    scope = OwnerScope(owner_id="alice", all_owned=True)
    spans = {"resource": _RESOURCE, "scopeSpans": [{"spans": [_OPERATION]}]}
    payload = json.dumps({"resourceSpans": [spans]}).encode()

    async def publish_span(owner: OwnedLog | UnownedLog) -> None:
        await writer.append_signal(ArchivedSignalBatch(
            signal=_SPAN, raw_payload=payload, encoding="json", received_at=datetime.now(UTC), owner=owner,
        ))
        claim = await store.claim()
        assert isinstance(claim, Claim)
        assert await store.complete(claim, project_receipt(claim.receipt))

    await publish_span(OwnedLog(kind="owned", owner_id="alice"))
    await publish_span(UnownedLog(kind="unowned"))
    snapshot = await reader.projection(scope, LATEST)
    await publish_span(OwnedLog(kind="owned", owner_id="bob"))
    combined = await reader.projection(scope, LATEST)
    assert {item.evidence.owner for item in combined.activities} == {"alice", "bob"}
    assert len({item.id for item in combined.activities}) == len(combined.activities) == 2
    personal = await reader.projection(OwnerScope(owner_id="alice"), LATEST)
    assert snapshot == personal
    assert await reader.projection(scope, snapshot.watermark) == snapshot


async def append_and_claim(writer: TelemetryAnalyticsWriter, store: ProjectionStore, signal: TelemetrySignal) -> Claim:
    owner = OwnedLog(kind="owned", owner_id="alice")
    if signal == _LOG:
        logs = {"resource": _RESOURCE, "scopeLogs": [{"logRecords": [_RECORD]}]}
        source = LogArchiveSource(
            raw_payload=json.dumps({"resourceLogs": [logs]}).encode(),
            encoding="json", received_at=datetime.now(UTC), owner=owner,
        )
        records = normalize_archived_logs(source).records
        await writer.append_logs(ArchivedLogWriteBatch(**source.model_dump(), records=records))
    else:
        spans = {"resource": _RESOURCE, "scopeSpans": [{"spans": [_OPERATION]}]}
        await writer.append_signal(ArchivedSignalBatch(
            signal=TelemetrySignal.TRACES, raw_payload=json.dumps({"resourceSpans": [spans]}).encode(),
            encoding="json", received_at=datetime.now(UTC), owner=owner,
        ))
    claim = await store.claim()
    assert isinstance(claim, Claim)
    assert claim.receipt.signal == signal
    return claim


async def publish(
    writer: TelemetryAnalyticsWriter, store: ProjectionStore, order: tuple[TelemetrySignal, ...],
) -> list[Claim]:
    claims = []
    for signal in order:
        claim = await append_and_claim(writer, store, signal)
        assert await store.complete(claim, project_receipt(claim.receipt))
        claims.append(claim)
    return claims


def assert_correlated(
    claims: Sequence[Claim], facts: Sequence[Mapping[str, Any]], links: Sequence[Mapping[str, Any]],
) -> None:
    assert len(facts) == 1
    row = facts[0]
    activity = json.loads(row["activity_json"])
    assert activity["fact"]["kind"] == "execute_tool"
    assert activity["fact"]["outcome"] == "error"
    assert activity["time_basis"] == "start"
    assert activity["event_ns"] == _START
    assert activity["duration_ns"] == _DURATION
    assert [
        (link["receipt_id"], link["position"], link["signal"], link["activity_id"]) for link in links
    ] == [(claim.receipt.id, 0, claim.receipt.signal.value, row["activity_id"]) for claim in claims]
