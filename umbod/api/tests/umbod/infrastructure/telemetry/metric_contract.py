from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from google.protobuf.json_format import MessageToJson
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from pydantic import TypeAdapter, ValidationError

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics import ArchivedSignalBatch, OwnedLog
from umbod.core.telemetry.analytics.ports import TelemetryAnalyticsReader, TelemetryAnalyticsWriter
from umbod.core.telemetry.genai import UNAVAILABLE
from umbod.core.telemetry.genai.metrics import Interval, MetricPoint, account_metrics
from umbod.core.telemetry.processing import Claim, ProjectionStore, Receipt
from umbod.core.telemetry.reporting import Coverage, Filters, OwnerScope, Selection, Window
from umbod.core.telemetry.reporting.projection import LATEST
from umbod.core.telemetry.reporting.usage_query import usage_query
from umbod.infrastructure.telemetry.projection import project_receipt
from umbod.infrastructure.telemetry.values import to_microseconds

POINTS_SQL = """
    SELECT receipt_id, position, resource_index, scope_index, record_index, point_index,
           owner_id, received_at_us, stream_id, CAST(point_json AS TEXT) AS point_json
    FROM analytics_metric_points ORDER BY receipt_id, position
"""
ACTIVITY_SQL = "SELECT 1 FROM analytics_activity_facts UNION ALL SELECT 1 FROM analytics_projection_evidence"


def _request() -> ExportMetricsServiceRequest:
    request = ExportMetricsServiceRequest()
    request.resource_metrics.add()
    resource = request.resource_metrics.add()
    attributes = resource.resource.attributes
    attributes.add(key="service.instance.id").value.string_value = "instance"
    attributes.add(key="owner_id").value.string_value = "secret-owner"
    resource.scope_metrics.add()
    scope = resource.scope_metrics.add()
    scope.scope.name = "instrumentation"
    scope.scope.attributes.add(key="private").value.string_value = "secret-scope"
    counter = scope.metrics.add(name="gen_ai.client.inference.usage.input_tokens", unit="{token}").sum
    counter.is_monotonic = True
    counter.aggregation_temporality = 1
    for start, end, value in [(10, 20, 5), (20, 40, 7)]:
        point = counter.data_points.add(start_time_unix_nano=start, time_unix_nano=end, as_int=value)
        point.attributes.add(key="gen_ai.request.model").value.string_value = "model"
        point.attributes.add(key="prompt").value.string_value = "secret-prompt"
    return request


async def persist_reordered_retry(writer: TelemetryAnalyticsWriter, store: ProjectionStore) -> list[Receipt]:
    request = _request()
    original = MessageToJson(
        request, use_integers_for_enums=True, always_print_fields_with_no_presence=True,
    ).encode()
    resource = request.resource_metrics[1]
    resource.resource.attributes.reverse()
    points = resource.scope_metrics[1].metrics[0].sum.data_points
    points.reverse()
    for point in points:
        point.attributes.reverse()

    receipts: list[Receipt] = []
    for encoding, payload in (("json", original), ("protobuf", request.SerializeToString())):
        await writer.append_signal(ArchivedSignalBatch(
            signal=TelemetrySignal.METRICS, encoding=encoding, raw_payload=payload,
            owner=OwnedLog(kind="owned", owner_id="trusted"), received_at=datetime.now(UTC),
        ))
        claim = await store.claim()
        assert isinstance(claim, Claim)
        assert await store.complete(claim, project_receipt(claim.receipt))
        receipts.append(claim.receipt)
    return receipts


async def assert_metric_report(reader: TelemetryAnalyticsReader) -> None:
    start = datetime(1970, 1, 1, tzinfo=UTC)
    selection = Selection(
        owner=OwnerScope(owner_id="trusted"), filters=Filters(),
        window=Window(start=start, end=start + timedelta(seconds=1)),
    )
    projection = await reader.projection(selection.owner, LATEST)
    report = usage_query(selection, projection.activities, projection.points)
    admin = await reader.projection(OwnerScope(owner_id="reader", all_owned=True), LATEST)
    assert admin == projection
    assert report.input_tokens.value == 12
    assert report.input_tokens.coverage is Coverage.PARTIAL
    assert report.output_tokens.value is UNAVAILABLE
    other = selection.model_copy(update={"owner": OwnerScope(owner_id="other")})
    foreign = await reader.projection(other.owner, LATEST)
    assert not foreign.activities and not foreign.points
    assert usage_query(other, foreign.activities, foreign.points).input_tokens.value is UNAVAILABLE
    invalid_owner = selection.owner.model_copy(update={"owner_id": "unowned"})
    with pytest.raises(ValidationError):
        await reader.projection(invalid_owner, LATEST)


def assert_metric_retry(rows: Sequence[Mapping[str, object]], receipts: list[Receipt]) -> None:
    assert len(rows) == 4
    adapter = TypeAdapter(MetricPoint)
    points: list[MetricPoint] = []
    for index, row in enumerate(rows):
        receipt = receipts[index // 2]
        position = index % 2
        encoded = row["point_json"]
        assert isinstance(encoded, str)
        assert "secret" not in encoded and "prompt" not in encoded
        point = adapter.validate_json(encoded)
        assert row["owner_id"] == point.evidence.owner == "trusted"
        assert row["receipt_id"] == receipt.id
        assert point.evidence.receipt_id == str(receipt.id)
        assert row["received_at_us"] == to_microseconds(receipt.received_at)
        assert point.evidence.receipt_ns == to_microseconds(receipt.received_at) * 1000
        assert row["position"] == row["point_index"] == point.evidence.position == position
        assert (row["resource_index"], row["scope_index"], row["record_index"]) == (1, 1, 0)
        assert row["stream_id"] == point.stream.id
        assert point.stream.dimensions == (("gen_ai.request.model", "model"),)
        points.append(point)

    assert [point.value for point in points] == [5, 7, 7, 5]
    for original, retry in zip(points[:2], reversed(points[2:]), strict=True):
        assert replace(retry, evidence=replace(
            retry.evidence, receipt_id=original.evidence.receipt_id,
            receipt_ns=original.evidence.receipt_ns, position=original.evidence.position,
        )) == original
    usage, = account_metrics(points, Interval(10, 40), preferred={})
    assert usage.tokens == 12
    assert not usage.partial
    assert [len(item.evidence) for item in usage.contributions] == [2, 2]
