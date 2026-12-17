from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from json import dumps

from .models import GENAI_REVISION, Disposition, Evidence
from .usage import UNAVAILABLE, TokenCount


class Temporality(IntEnum):
    DELTA = 1
    CUMULATIVE = 2


class Measure(StrEnum):
    INPUT = "input_tokens"
    OUTPUT = "output_tokens"
    CACHE_READ = "cache_read.input_tokens"
    CACHE_WRITE = "cache_write.input_tokens"
    REASONING = "reasoning.output_tokens"


_COUNTERS = {f"gen_ai.client.inference.usage.{key}": key for key in Measure}
_HISTOGRAMS = {
    "gen_ai.client.inference.operation.input_tokens": Measure.INPUT,
    "gen_ai.client.inference.operation.output_tokens": Measure.OUTPUT,
    "gen_ai.client.embeddings.operation.input_tokens": Measure.INPUT,
}


@dataclass(frozen=True, slots=True)
class MetricStream:
    id: str
    instrument: str
    measure: Measure
    dimensions: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class MetricPoint:
    evidence: Evidence
    stream: MetricStream
    temporality: Temporality
    start_ns: int
    end_ns: int
    value: TokenCount
    adapter_version: str


def _unsigned(value: object) -> int:
    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdigit()
        and len(value) <= 20
    ):
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**64 else -1


def _tokens(point: Mapping[str, object], counter: bool) -> TokenCount:
    if _unsigned(point.get("flags", 0)) & 1:
        return UNAVAILABLE
    if counter and "asInt" in point:
        count = _unsigned(point["asInt"])
        return count if 0 <= count < 2**63 else UNAVAILABLE
    value = point.get("asDouble" if counter else "sum")
    if type(value) in (float, int) and 0 <= value < 2**53 and int(value) == value:
        return int(value)
    return UNAVAILABLE


def _dimensions(attributes: Mapping[str, object]) -> tuple[tuple[str, str], ...]:
    allowed = {
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.response.model",
        "gen_ai.agent.name",
        "gen_ai.token.modality",
    }
    return tuple(
        sorted(
            (key, value)
            for key, value in attributes.items()
            if key in allowed
            and isinstance(value, str)
            and value.strip()
            and len(value) <= 256
            and value.isprintable()
        )
    )


def map_metric(
    evidence: Evidence,
    metric: Mapping[str, object],
    point: Mapping[str, object],
    *,
    resource_id: str,
    scope_id: str,
    attributes: Mapping[str, object],
) -> MetricPoint | Disposition:
    name = metric.get("name")
    if not isinstance(name, str) or metric.get("unit") != "{token}":
        return Disposition.UNMAPPED
    counter = name in _COUNTERS
    if not counter and name not in _HISTOGRAMS:
        return Disposition.UNMAPPED
    data = (
        metric.get("sum")
        if counter
        else metric.get("histogram", metric.get("exponentialHistogram"))
    )
    if not isinstance(data, Mapping) or (
        counter and data.get("isMonotonic") is not True
    ):
        return Disposition.UNMAPPED
    mode = data.get("aggregationTemporality")
    if type(mode) is not int or mode not in Temporality:
        return Disposition.FAILED
    start = _unsigned(point.get("startTimeUnixNano", 0))
    end = _unsigned(point.get("timeUnixNano"))
    if start < 0 or end <= 0 or start > end:
        return Disposition.FAILED
    stream_id = evidence.scoped_id(
        "metric",
        resource_id,
        evidence.resource_schema_url,
        scope_id,
        evidence.scope_schema_url,
        name,
        "{token}",
        dumps(dict(attributes), sort_keys=True, separators=(",", ":")),
    )
    measure = _COUNTERS[name] if counter else _HISTOGRAMS[name]
    return MetricPoint(
        evidence,
        MetricStream(stream_id, name, measure, _dimensions(attributes)),
        Temporality(mode),
        start,
        end,
        _tokens(point, counter),
        f"{GENAI_REVISION}:metrics:1",
    )


@dataclass(frozen=True, slots=True, order=True)
class Interval:
    start_ns: int
    end_ns: int

    def __post_init__(self) -> None:
        if self.start_ns < 0 or self.start_ns >= self.end_ns:
            raise ValueError("Invalid metric interval")

    def overlaps(self, other: Interval) -> bool:
        return self.start_ns < other.end_ns and self.end_ns > other.start_ns


@dataclass(frozen=True, slots=True)
class Contribution:
    interval: Interval
    tokens: int
    evidence: tuple[Evidence, ...]


@dataclass(frozen=True, slots=True)
class MetricUsage:
    stream: MetricStream
    contributions: tuple[Contribution, ...]
    partial: bool

    @property
    def tokens(self) -> TokenCount:
        if not self.contributions:
            return UNAVAILABLE
        return sum(item.tokens for item in self.contributions)


@dataclass(frozen=True, slots=True)
class _Reading:
    time: int
    value: TokenCount
    evidence: tuple[Evidence, ...]


def _reading(time: int, points: list[MetricPoint]) -> _Reading:
    values = {point.value for point in points}
    evidence = sorted(
        {point.evidence for point in points}, key=lambda e: (e.receipt_id, e.position)
    )
    return _Reading(
        time, values.pop() if len(values) == 1 else UNAVAILABLE, tuple(evidence)
    )


def _candidates(
    points: list[MetricPoint], window: Interval
) -> tuple[list[Contribution], bool]:
    epochs: dict[tuple[Temporality, int, str], dict[int, list[MetricPoint]]] = (
        defaultdict(lambda: defaultdict(list))
    )
    for point in points:
        evidence = point.evidence
        isolation = "" if evidence.instance.strip() else evidence.receipt_id
        epochs[point.temporality, point.start_ns, isolation][point.end_ns].append(point)
    candidates: list[Contribution] = []
    partial = False
    for (mode, start, _isolation), samples in epochs.items():
        baseline = _Reading(start, 0 if start else UNAVAILABLE, ())
        for end, group in sorted(samples.items()):
            current = _reading(end, group)
            if end > window.start_ns and baseline.time < window.end_ns:
                if (
                    baseline.time < end
                    and isinstance(current.value, int)
                    and isinstance(baseline.value, int)
                    and current.value >= baseline.value
                ):
                    candidates.append(
                        Contribution(
                            Interval(baseline.time, end),
                            current.value - baseline.value,
                            baseline.evidence + current.evidence,
                        )
                    )
                else:
                    partial = True
            if mode is Temporality.CUMULATIVE:
                baseline = current
    return candidates, partial


def _account_stream(
    points: list[MetricPoint],
    window: Interval,
    preferred: Iterable[Interval],
) -> MetricUsage:
    candidates, partial = _candidates(points, window)
    ordered = sorted(candidates, key=lambda item: item.interval)
    confirmed: list[Contribution] = []
    previous_end = 0
    exclusions = sorted(preferred, reverse=True)
    for index, item in enumerate(ordered):
        interval = item.interval
        while exclusions and exclusions[-1].end_ns <= interval.start_ns:
            exclusions.pop()
        overlap = interval.start_ns < previous_end or (
            index + 1 < len(ordered) and interval.overlaps(ordered[index + 1].interval)
        )
        previous_end = max(previous_end, interval.end_ns)
        if (
            overlap
            or interval.start_ns < window.start_ns
            or interval.end_ns > window.end_ns
            or (exclusions and interval.overlaps(exclusions[-1]))
        ):
            partial = True
            continue
        if confirmed and confirmed[-1].interval.end_ns < interval.start_ns:
            partial = True
        confirmed.append(item)
    if confirmed and (
        confirmed[0].interval.start_ns > window.start_ns
        or confirmed[-1].interval.end_ns < window.end_ns
    ):
        partial = True
    return MetricUsage(points[0].stream, tuple(confirmed), partial)


def _potential_overlap(counter: MetricStream, histogram: MetricStream) -> bool:
    if histogram.instrument.startswith("gen_ai.client.embeddings."):
        return False
    labels = dict(histogram.dimensions)
    return all(
        labels.get(key, value) == value
        for key, value in counter.dimensions
        if key != "gen_ai.token.modality"
    )


def account_metrics(
    points: Iterable[MetricPoint],
    window: Interval,
    *,
    preferred: Mapping[str, Iterable[Interval]],
) -> tuple[MetricUsage, ...]:
    streams: dict[str, list[MetricPoint]] = defaultdict(list)
    for point in points:
        streams[point.stream.id].append(point)
    counters: dict[str, list[MetricUsage]] = defaultdict(list)
    results: dict[str, MetricUsage] = {}
    for key, group in sorted(
        streams.items(), key=lambda pair: pair[1][0].stream.instrument in _HISTOGRAMS
    ):
        point = group[0]
        scope = point.evidence.scoped_id("inference_tokens", point.stream.measure)
        excluded = list(preferred.get(key, ()))
        if point.stream.instrument in _HISTOGRAMS:
            excluded.extend(
                item.interval
                for counter in counters[scope]
                if _potential_overlap(counter.stream, point.stream)
                for item in counter.contributions
            )
        result = _account_stream(group, window, excluded)
        if point.stream.instrument in _COUNTERS:
            counters[scope].append(result)
        results[key] = result
    return tuple(results[key] for key in sorted(results))
