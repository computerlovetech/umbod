from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from re import fullmatch

from umbod.core.telemetry.normalization import NormalizedLogRecord
from umbod.core.telemetry.normalization.models import (
    ModelRequest,
    ReportedDuration,
    ToolActivity,
)

from .models import GENAI_REVISION, Activity, Disposition, Evidence, Fact, Span
from .producer import producer_fact
from .spans import declared_span, hermes_span, outcome_conflict, standard_span
from .usage import UNAVAILABLE, Unavailable


@dataclass(frozen=True, slots=True)
class SpanAdapter:
    version: str
    interpret: Callable[[Span], Fact | Disposition]


HERMES = SpanAdapter("hermes:1", hermes_span)
_STANDARD = SpanAdapter("genai:1", standard_span)


def _span_links(span: Span) -> tuple[tuple[str, str], ...]:
    links = {"trace_id": span.trace_id, "span_id": span.span_id}
    if _valid_id(span.parent_id, 16):
        links["parent_span_id"] = span.parent_id
    return tuple(links.items())


def _log_duration(record: NormalizedLogRecord) -> int | Unavailable:
    activity = record.activity
    if not isinstance(activity, (ToolActivity, ModelRequest)) or not isinstance(
        activity.duration, ReportedDuration
    ):
        return UNAVAILABLE
    multiplier = {"nanoseconds": 1, "milliseconds": 1_000_000, "seconds": 1_000_000_000}
    return int(
        Decimal(str(activity.duration.value)) * multiplier[activity.duration.unit]
    )


def _valid_id(value: str, length: int) -> bool:
    return (
        len(value) == length
        and fullmatch("[0-9a-f]+", value) is not None
        and int(value, 16) != 0
    )


def map_span(
    evidence: Evidence, span: Span, adapters: Mapping[str, SpanAdapter]
) -> Activity | Disposition:
    if not _valid_id(span.trace_id, 32) or not _valid_id(span.span_id, 16):
        return Disposition.FAILED
    adapter = adapters.get(evidence.harness.family, _STANDARD)
    result = declared_span(span, adapter.interpret)
    version = f"umbod:1:{adapter.version}"
    if result is Disposition.UNMAPPED:
        result = adapter.interpret(span)
        version = adapter.version
    if result is Disposition.UNMAPPED and adapter is not _STANDARD:
        result = _STANDARD.interpret(span)
        version = _STANDARD.version
    if isinstance(result, Disposition):
        return result
    links = _span_links(span)
    if outcome_conflict(span, result):
        links += (("umbod.diagnostic", "outcome_conflict"),)
    return Activity(
        id=evidence.scoped_id("span", span.trace_id, span.span_id),
        evidence=evidence,
        event_ns=span.start_ns if span.start_ns > 0 else evidence.receipt_ns,
        time_basis="start" if span.start_ns > 0 else "receipt",
        duration_ns=span.end_ns - span.start_ns
        if 0 < span.start_ns <= span.end_ns
        else UNAVAILABLE,
        end_ns=span.end_ns if span.end_ns > 0 else UNAVAILABLE,
        adapter_version=f"{GENAI_REVISION}:{version}",
        fact=replace(result, dimensions=result.dimensions + links),
    )


def map_log(evidence: Evidence, record: NormalizedLogRecord) -> Activity | Disposition:
    result = producer_fact(record)
    if isinstance(result, Disposition):
        return result
    timestamps = record.timestamps
    if timestamps.source_ns > 0:
        time, basis = timestamps.source_ns, "event"
    elif timestamps.observed_ns > 0:
        time, basis = timestamps.observed_ns, "observed"
    else:
        time, basis = evidence.receipt_ns, "receipt"
    return Activity(
        id=evidence.scoped_id("log", evidence.receipt_id, str(evidence.position)),
        evidence=evidence,
        event_ns=time,
        time_basis=basis,
        duration_ns=_log_duration(record),
        end_ns=UNAVAILABLE,
        adapter_version=f"{GENAI_REVISION}:{record.mapping.mapping_id}:{record.mapping.mapping_version}:1",
        fact=result,
    )
