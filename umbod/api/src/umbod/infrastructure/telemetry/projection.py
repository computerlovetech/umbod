from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from json import dumps
from typing import Literal, cast

from google.protobuf.json_format import MessageToDict, ParseError
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span as OtlpSpan
from pydantic import JsonValue

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.adapters import otlp_validation
from umbod.core.telemetry.adapters.otlp_normalization import normalize_analytics_logs
from umbod.core.telemetry.genai import (
    HERMES, Activity, Disposition, Evidence, Harness, Span, map_log, map_span,
)
from umbod.core.telemetry.genai.correlation import operation_identity
from umbod.core.telemetry.genai.metrics import MetricPoint, map_metric
from umbod.core.telemetry.normalization import NormalizedLogRecord
from umbod.core.telemetry.normalization.evidence import bounded_text_evidence, schema_url_evidence
from umbod.core.telemetry.normalization.models import TextValue
from umbod.core.telemetry.processing import Projection, Receipt

_Object = dict[str, JsonValue]
_FIELDS = {
    TelemetrySignal.LOGS: ("resourceLogs", "scopeLogs", "logRecords"),
    TelemetrySignal.TRACES: ("resourceSpans", "scopeSpans", "spans"),
    TelemetrySignal.METRICS: ("resourceMetrics", "scopeMetrics", "metrics"),
}
_HARNESSES = {
    "codex": ("codex", "Codex", "cli"),
    "codex_exec": ("codex", "Codex", "exec"),
    "claude-code": ("claude", "Claude Code", "cli"),
    "claude-code-desktop": ("claude", "Claude Code", "desktop"),
    "hermes-agent": ("hermes", "Hermes", "agent"),
    "hermes": ("hermes", "Hermes", ""),
    "hermes-gateway": ("hermes", "Hermes", "gateway"),
}
_STATUS: dict[int, Literal["ok", "error", "unset"]] = {0: "unset", 1: "ok", 2: "error"}
_INVALID = (ValueError, TypeError, ParseError, OverflowError, RecursionError)


def _object(value: JsonValue) -> _Object:
    if not isinstance(value, dict):
        raise ValueError
    return value


def _items(parent: _Object, key: str) -> list[JsonValue]:
    items = parent.get(key, [])
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValueError
    return items


def _text(value: JsonValue) -> str:
    return value if isinstance(value, str) else ""


def _optional_object(value: JsonValue) -> _Object:
    return {} if value is None else _object(value)


def _schema_url(container: _Object) -> str:
    approved = schema_url_evidence(_text(container.get("schemaUrl")))
    return approved.value if isinstance(approved, TextValue) else ""


def _bounded_attribute(key: str, value: str) -> str:
    bounded = bounded_text_evidence(value)
    if isinstance(bounded, TextValue):
        return bounded.value
    if key == "service.version":
        return ""
    return "sha256:" + sha256(value.encode()).hexdigest()


def _service_attributes(resource: _Object) -> dict[str, str]:
    attributes: dict[str, str] = {}
    for raw in _items(_optional_object(resource.get("resource")), "attributes"):
        item = _object(raw)
        key = _text(item.get("key"))
        if key in ("service.name", "service.version", "service.instance.id"):
            value = _text(_optional_object(item.get("value")).get("stringValue"))
            attributes[key] = _bounded_attribute(key, value)
    return attributes


def _harness(service: str, version: str) -> Harness:
    if service in _HARNESSES:
        return Harness(*_HARNESSES[service], version)
    family = "unknown"
    if service:
        family += ":" + sha256(service.encode()).hexdigest()
    return Harness(family, "Unknown", "", "")


def _evidence(receipt: Receipt, resource: _Object, attributes: dict[str, str]) -> Evidence:
    elapsed = receipt.received_at - datetime(1970, 1, 1, tzinfo=UTC)
    return Evidence(
        owner=receipt.owner.owner_id if receipt.owner.kind == "owned" else "unowned",
        instance=attributes.get("service.instance.id", ""),
        harness=_harness(attributes.get("service.name", ""), attributes.get("service.version", "")),
        receipt_id=str(receipt.id),
        position=0,
        receipt_ns=(elapsed.days * 86400 + elapsed.seconds) * 1_000_000_000 + elapsed.microseconds * 1000,
        resource_schema_url=_schema_url(resource),
        scope_schema_url="",
    )


def _span(record: OtlpSpan) -> Span:
    attributes = {
        item.key: getattr(item.value, field)
        for item in record.attributes
        if (field := item.value.WhichOneof("value")) in ("string_value", "int_value", "double_value", "bool_value")
    }
    return Span(
        trace_id=record.trace_id.hex(),
        span_id=record.span_id.hex(),
        parent_id=record.parent_span_id.hex(),
        start_ns=record.start_time_unix_nano,
        end_ns=record.end_time_unix_nano,
        status=_STATUS.get(record.status.code, "unset"),
        attributes=attributes,
    )


@dataclass(frozen=True, slots=True)
class _Scope:
    evidence: Evidence
    resource: _Object
    instrumentation: _Object

    def log_payload(self, record: JsonValue) -> _Object:
        logs = {
            "scope": self.instrumentation,
            "schemaUrl": self.evidence.scope_schema_url,
            "logRecords": [record],
        }
        return {"resourceLogs": [{**self.resource, "scopeLogs": [logs]}]}


def _scope(evidence: Evidence, attributes: dict[str, str], scope: _Object) -> _Scope:
    info = _optional_object(scope.get("scope"))
    return _Scope(
        evidence=replace(evidence, scope_schema_url=_schema_url(scope)),
        resource={
            "resource": {"attributes": [
                {"key": key, "value": {"stringValue": value}}
                for key, value in attributes.items()
            ]},
            "schemaUrl": evidence.resource_schema_url,
        },
        instrumentation={
            key: _bounded_attribute(key, _text(info[key])) for key in ("name", "version") if key in info
        },
    )


def _identity_attributes(record: _Object) -> dict[str, object]:
    attributes: dict[str, object] = {}
    for raw in _items(record, "attributes"):
        item = _object(raw)
        key = _text(item.get("key"))
        value = _optional_object(item.get("value"))
        scalar = value.get("stringValue", value.get("intValue"))
        if key in attributes and attributes[key] != scalar:
            scalar = None
        attributes[key] = scalar
    for field, key in (("traceId", "trace_id"), ("spanId", "span_id")):
        if field in record:
            identifier = _text(record[field]).lower()
            attributes[key] = identifier if attributes.get(key, identifier) == identifier else None
    return attributes


def _correlate(
    receipt: Receipt, mapped: Activity | Disposition, record: _Object,
) -> Activity | Disposition:
    if isinstance(mapped, Disposition):
        return mapped
    attributes = _identity_attributes(record)
    identity = operation_identity(mapped, attributes)
    dimensions = list(mapped.fact.dimensions)
    if identity.ambiguous:
        dimensions.append(("umbod.diagnostic", "ambiguous_identity"))
    dimensions.extend(("umbod.operation.alias", mapped.evidence.scoped_id(receipt.owner.kind, alias)) for alias in identity.aliases)
    if receipt.signal == TelemetrySignal.LOGS:
        dimensions.append(("umbod.outcome.authority", "explicit"))
    operation_id = mapped.evidence.scoped_id(receipt.owner.kind, identity.operation_id)
    return replace(mapped, id=operation_id, fact=replace(mapped.fact, dimensions=tuple(dimensions)))


def _activity(
    receipt: Receipt, scope: _Scope, record: JsonValue, position: int,
) -> Activity | Disposition:
    try:
        evidence = replace(scope.evidence, position=position)
        if receipt.signal == TelemetrySignal.LOGS:
            payload = scope.log_payload(record)
            batch = normalize_analytics_logs(payload, receipt.received_at, receipt.owner)
            normalized = batch.records[0].normalization
            if isinstance(normalized, NormalizedLogRecord):
                return _correlate(receipt, map_log(evidence, normalized), _object(record))
            return Disposition.FAILED
        request = cast(ExportTraceServiceRequest, otlp_validation.parse_message(
            receipt.signal, {"resourceSpans": [{"scopeSpans": [{"spans": [record]}]}]},
        ))
        span = _span(request.resource_spans[0].scope_spans[0].spans[0])
        return _correlate(receipt, map_span(evidence, span, {"hermes": HERMES}), _object(record))
    except _INVALID:
        return Disposition.FAILED


def _metric_attributes(source: _Object) -> _Object:
    result: _Object = {}
    for raw in _items(source, "attributes"):
        item = _object(raw)
        key = _text(item.get("key"))
        if key in result:
            raise ValueError("Duplicate metric dimension")
        value = _optional_object(item.get("value"))
        result[key] = value["stringValue"] if "stringValue" in value else value
    return result


def _stream_component(source: _Object, namespace: str) -> str:
    fields = {**source, "attributes": _metric_attributes(source)}
    return sha256(dumps([namespace, fields], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _stream_ids(resource: _Object, scope: _Object, owner_kind: str) -> tuple[str, str]:
    payload = {"resourceMetrics": [{
        "resource": _optional_object(resource.get("resource")),
        "scopeMetrics": [{"scope": _optional_object(scope.get("scope"))}],
    }]}
    message = otlp_validation.parse_message(TelemetrySignal.METRICS, payload)
    canonical = MessageToDict(message, use_integers_for_enums=True)["resourceMetrics"][0]
    return (
        _stream_component(canonical.get("resource", {}), owner_kind),
        _stream_component(canonical["scopeMetrics"][0].get("scope", {}), "scope"),
    )


def _points(
    metric: _Object, evidence: Evidence, resource_id: str, scope_id: str, offset: int,
) -> Iterator[MetricPoint | Disposition]:
    position = offset
    for variant in ("gauge", "sum", "histogram", "exponentialHistogram", "summary"):
        if metric.get(variant) is None:
            continue
        data = _object(metric[variant])
        for point in _items(data, "dataPoints"):
            single = {**metric, variant: {**data, "dataPoints": [point]}}
            try:
                message = otlp_validation.parse_message(
                    TelemetrySignal.METRICS,
                    {"resourceMetrics": [{"scopeMetrics": [{"metrics": [single]}]}]},
                )
                canonical = MessageToDict(message, use_integers_for_enums=True)
                instrument = canonical["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]
                sample = instrument[variant]["dataPoints"][0]
                yield map_metric(
                    replace(evidence, position=position), instrument, sample,
                    resource_id=resource_id, scope_id=scope_id, attributes=_metric_attributes(sample),
                )
            except (*_INVALID, KeyError, IndexError):
                yield Disposition.FAILED
            position += 1


def project_receipt(receipt: Receipt) -> tuple[Projection, ...]:
    resources, scopes, records = _FIELDS[receipt.signal]
    projections: list[Projection] = []
    try:
        payload = otlp_validation.decode_payload(receipt.signal, receipt.encoding, receipt.raw_payload)
        for ri, raw_resource in enumerate(_items(payload, resources)):
            resource = _object(raw_resource)
            attributes = _service_attributes(resource)
            evidence = _evidence(receipt, resource, attributes)
            for si, raw_scope in enumerate(_items(resource, scopes)):
                scope = _object(raw_scope)
                context = _scope(evidence, attributes, scope)
                if receipt.signal == TelemetrySignal.METRICS:
                    resource_id, scope_id = _stream_ids(resource, scope, receipt.owner.kind)
                for index, record in enumerate(_items(scope, records)):
                    if receipt.signal == TelemetrySignal.METRICS:
                        points = _points(_object(record), context.evidence, resource_id, scope_id, len(projections))
                        for point, result in enumerate(points):
                            projections.append(Projection(len(projections), ri, si, index, point, result))
                    else:
                        position = len(projections)
                        activity = _activity(receipt, context, record, position)
                        projections.append(Projection(position, ri, si, index, 0, activity))
    except (*_INVALID, DecodeError):
        raise ValueError("Unreadable OTLP receipt") from None
    return tuple(projections)
