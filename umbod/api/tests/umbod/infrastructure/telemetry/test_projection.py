import json
from datetime import UTC, datetime
from typing import Literal

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.adapters.otlp_validation import parse_message
from umbod.core.telemetry.analytics import LogOwnership, OwnedLog, UnownedLog
from umbod.core.telemetry.genai import Activity, Disposition, Harness, Kind, Outcome
from umbod.core.telemetry.processing import Projection, Receipt
from umbod.infrastructure.telemetry.projection import project_receipt

_UNOWNED = UnownedLog(kind="unowned")


def _receipt(
    signal: TelemetrySignal, encoding: Literal["json", "protobuf"], payload: bytes, owner: LogOwnership,
) -> Receipt:
    return Receipt(
        id=42, signal=signal, encoding=encoding, raw_payload=payload, owner=owner,
        received_at=datetime(2026, 1, 1, microsecond=123456, tzinfo=UTC),
    )


def _log_payload() -> bytes:
    resource = {
        "attributes": [
            {"key": "service.name", "value": {"stringValue": "codex_exec"}},
            {"key": "service.instance.id", "value": {"stringValue": "instance-a"}},
            {"key": "service.version", "value": {"stringValue": "1.2"}},
            {"key": "owner_id", "value": {"stringValue": "private-owner"}},
        ]
    }
    record = {
        "eventName": "codex.tool_result",
        "body": {"stringValue": "private-body"},
        "attributes": [
            {"key": "tool_name", "value": {"stringValue": "apply_patch"}},
            {"key": "prompt", "value": {"stringValue": "private-prompt"}},
        ],
    }
    scope = {
        "schemaUrl": "https://opentelemetry.io/schemas/1.30.0",
        "logRecords": [{"traceId": "invalid"}, record],
    }
    logs = {
        "resource": resource,
        "schemaUrl": "https://opentelemetry.io/schemas/1.29.0",
        "scopeLogs": [{}, scope],
    }
    payload = {"resourceLogs": [{"scopeLogs": [{"logRecords": [{}]}]}, logs]}
    return json.dumps(payload).encode()


def test_json_logs_preserve_provenance_without_copying_private_fields() -> None:
    receipt = _receipt(
        TelemetrySignal.LOGS, "json", _log_payload(),
        OwnedLog(kind="owned", owner_id="trusted"),
    )

    first, failed, mapped = project_receipt(receipt)

    assert first == Projection(0, 0, 0, 0, 0, Disposition.UNMAPPED)
    assert failed == Projection(1, 1, 1, 0, 0, Disposition.FAILED)
    activity = mapped.result
    assert isinstance(activity, Activity)
    assert mapped == Projection(2, 1, 1, 1, 0, activity)
    assert activity.fact.kind is Kind.EXECUTE_TOOL
    evidence = activity.evidence
    assert evidence.owner == "trusted"
    assert evidence.instance == "instance-a"
    assert evidence.harness == Harness("codex", "Codex", "exec", "1.2")
    assert (evidence.receipt_id, evidence.position) == ("42", 2)
    assert evidence.receipt_ns == 1767225600123456000
    assert evidence.resource_schema_url == "https://opentelemetry.io/schemas/1.29.0"
    assert evidence.scope_schema_url == "https://opentelemetry.io/schemas/1.30.0"
    assert "private" not in repr(activity)


def test_metadata_is_bounded_and_only_approved_schema_urls_survive() -> None:
    payload = json.loads(_log_payload())
    resource = payload["resourceLogs"][1]
    resource["schemaUrl"] = "https://opentelemetry.io/schemas/1.29.0?token=private"
    resource["scopeLogs"][1]["schemaUrl"] = "https://private.example/schema"
    for attribute in resource["resource"]["attributes"][1:3]:
        attribute["value"]["stringValue"] = "private" * 1000

    result = project_receipt(_receipt(TelemetrySignal.LOGS, "json", json.dumps(payload).encode(), _UNOWNED))[-1].result

    assert isinstance(result, Activity)
    assert result.evidence.resource_schema_url == result.evidence.scope_schema_url == ""
    assert result.evidence.harness.version == ""
    assert result.evidence.instance.startswith("sha256:")
    assert "private" not in repr(result)


def test_nullable_optional_metadata_matches_absent_metadata() -> None:
    payload = b'''{"resourceSpans":[{"resource":null,"scopeSpans":[{"scope":null,"spans":[{
        "traceId":"1234567890abcdef1234567890abcdef","spanId":"1234567890abcdef",
        "attributes":[{"key":"gen_ai.operation.name","value":{"stringValue":"chat"}}]
    }]}]}]}'''
    (projection,) = project_receipt(_receipt(TelemetrySignal.TRACES, "json", payload, _UNOWNED))
    assert isinstance(projection.result, Activity)
    assert projection.result.fact.kind == Kind.CHAT


def _trace_payload(service: str) -> bytes:
    request = ExportTraceServiceRequest()
    resource = request.resource_spans.add(schema_url="https://opentelemetry.io/schemas/1.30.0")
    resource.resource.attributes.add(key="service.name").value.string_value = service
    scope = resource.scope_spans.add(schema_url="https://opentelemetry.io/schemas/1.31.0")
    scope.spans.add(trace_id=b"short")
    span = scope.spans.add(
        trace_id=b"\xaa" * 16, span_id=b"\xbb" * 8, name="private-span",
        start_time_unix_nano=11, end_time_unix_nano=33,
    )
    span.status.code = 1
    for key, value in {
        "gen_ai.operation.name": "execute_tool", "tool.name": "shell",
        "gen_ai.tool.call.arguments": "private-arguments", "harness.family": "hermes",
    }.items():
        span.attributes.add(key=key).value.string_value = value
    return request.SerializeToString()


@pytest.mark.parametrize("service", ["hermes-agent", "private-unknown"])
def test_protobuf_spans_only_apply_hermes_aliases_for_known_service(service: str) -> None:
    receipt = _receipt(TelemetrySignal.TRACES, "protobuf", _trace_payload(service), _UNOWNED)

    failed, mapped = project_receipt(receipt)

    assert failed == Projection(0, 0, 0, 0, 0, Disposition.FAILED)
    activity = mapped.result
    assert isinstance(activity, Activity)
    assert activity.evidence.owner == "unowned"
    assert activity.evidence.resource_schema_url == "https://opentelemetry.io/schemas/1.30.0"
    assert activity.evidence.scope_schema_url == "https://opentelemetry.io/schemas/1.31.0"
    assert activity.duration_ns == 22
    assert activity.fact.outcome is Outcome.SUCCESS
    dimensions = dict(activity.fact.dimensions)
    assert dimensions["trace_id"] == "aa" * 16
    assert ("gen_ai.tool.name" in dimensions) == (service == "hermes-agent")
    assert "private" not in repr(activity)


def test_unknown_services_have_distinct_private_identities_across_encodings() -> None:
    resources = []
    for service in ("private-service-a", "private-service-b"):
        resource = {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]}
        span = {
            "traceId": "ab" * 16,
            "spanId": "cd" * 8,
            "attributes": [{"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}}],
        }
        resources.append({"resource": resource, "scopeSpans": [{"spans": [span]}]})
    payload = {"resourceSpans": resources}
    signal = TelemetrySignal.TRACES
    binary = parse_message(signal, payload).SerializeToString()
    projections = project_receipt(_receipt(signal, "protobuf", binary, _UNOWNED))

    assert projections == project_receipt(_receipt(signal, "json", json.dumps(payload).encode(), _UNOWNED))
    first, second = (projection.result for projection in projections)
    assert isinstance(first, Activity)
    assert isinstance(second, Activity)
    assert first.id != second.id
    assert "private" not in repr((first, second))


def test_metrics_project_only_real_points_and_isolate_invalid_values() -> None:
    metrics = [
        {"gauge": {"dataPoints": []}},
        {"sum": {"dataPoints": [{"asInt": "7"}, {"asInt": "invalid"}]}},
        {},
        {"histogram": {"dataPoints": [{"count": "100"}]}},
    ]
    payload = {"resourceMetrics": [{"scopeMetrics": [{"metrics": metrics}]}]}
    receipt = _receipt(TelemetrySignal.METRICS, "json", json.dumps(payload).encode(), _UNOWNED)

    assert project_receipt(receipt) == (
        Projection(0, 0, 0, 1, 0, Disposition.UNMAPPED),
        Projection(1, 0, 0, 1, 1, Disposition.FAILED),
        Projection(2, 0, 0, 3, 0, Disposition.UNMAPPED),
    )


@pytest.mark.parametrize(
    "encoding,payload",
    [("json", b"private"), ("json", b'{"resourceLogs":"private"}'), ("protobuf", b"\xffprivate")],
)
def test_unreadable_receipt_raises_sanitized_error(
    encoding: Literal["json", "protobuf"], payload: bytes,
) -> None:
    receipt = _receipt(TelemetrySignal.LOGS, encoding, payload, _UNOWNED)
    with pytest.raises(ValueError, match=r"^Unreadable OTLP receipt$"):
        project_receipt(receipt)
