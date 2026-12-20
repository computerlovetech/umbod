from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta

from umbod.core.telemetry.genai import UNAVAILABLE, Activity, Evidence, Kind
from umbod.core.telemetry.genai.metrics import Interval, MetricPoint, MetricUsage, account_metrics
from umbod.core.telemetry.genai.usage import standard_usage

from .measures import Coverage, Tokens, UsageResult, summarize_usage
from .selection import ANY, UNKNOWN_PROVIDER, Selection

_REQUESTS = {
    Kind.CHAT,
    Kind.GENERATE_CONTENT,
    Kind.TEXT_COMPLETION,
    Kind.EMBEDDINGS,
    Kind.REALTIME_INFERENCE,
    Kind.MODEL_REQUEST,
}
_EMPTY = standard_usage({})
type _Scope = dict[str, str]
type _Aggregate = tuple[_Scope, Interval, int]
type _Aggregates = dict[str, list[_Aggregate]]


def _scope(evidence: Evidence, dimensions: tuple[tuple[str, str], ...]) -> _Scope:
    scope = {"owner": evidence.owner, "family": evidence.harness.family}
    if evidence.instance.strip():
        scope["instance"] = evidence.instance
    for key, value in dimensions:
        if key in {"gen_ai.provider.name", "gen_ai.request.model"} or (
            key == "gen_ai.conversation.id" and "instance" in scope
        ):
            scope[key] = value
    return scope


def _overlap(left: _Scope, right: _Scope) -> bool:
    return all(left[key] == right[key] for key in left.keys() & right.keys())


def _matches(selection: Selection, point: MetricPoint) -> bool:
    filters = selection.filters
    harness = point.evidence.harness
    labels = dict(point.stream.dimensions)
    model = labels.get("gen_ai.request.model", "")
    provider = labels.get("gen_ai.provider.name", UNKNOWN_PROVIDER if model else "")
    unsupported = (
        filters.agent,
        filters.tool,
        filters.outcome,
        filters.conversation_id,
    )
    return (
        selection.owner.includes(point.evidence.owner)
        and labels.get("gen_ai.operation.name") != Kind.FETCH_RESPONSE
        and all(value is ANY for value in unsupported)
        and filters.harness in (ANY, harness.family)
        and filters.variant in (ANY, harness.variant)
        and filters.provider in (ANY, provider)
        and filters.model in (ANY, model)
        and filters.operation in (ANY, labels.get("gen_ai.operation.name", ""))
    )


def _ns(instant: datetime) -> int:
    elapsed = instant - datetime(1970, 1, 1, tzinfo=UTC)
    return max(0, elapsed // timedelta(microseconds=1) * 1000)


def _confirmed(
    candidates: list[_Aggregate], preferred: list[_Scope]
) -> list[_Aggregate]:
    unique = {
        (tuple(sorted(scope.items())), interval, value): (scope, interval, value)
        for scope, interval, value in candidates
        if not any(_overlap(scope, item) for item in preferred)
    }
    ordered = sorted(unique.values(), key=lambda item: item[1])
    contested: set[int] = set()
    for index, (scope, interval, _) in enumerate(ordered):
        for other in range(index + 1, len(ordered)):
            labels, span, _ = ordered[other]
            if span.start_ns >= interval.end_ns:
                break
            if _overlap(scope, labels):
                contested.update((index, other))
    return [item for index, item in enumerate(ordered) if index not in contested]


def _combine(
    tokens: Tokens,
    preferred: list[_Scope],
    summaries: list[_Aggregate],
    metrics: list[_Aggregate],
) -> Tokens:
    accepted = _confirmed(summaries, preferred)
    accepted.extend(_confirmed(metrics, preferred + [item[0] for item in accepted]))
    value = tokens.value
    for _, _, amount in accepted:
        value = amount if value is UNAVAILABLE else value + amount
    if value is UNAVAILABLE:
        return tokens
    return Tokens(
        value=value,
        unit="tokens",
        coverage=Coverage.PARTIAL,
        samples=UNAVAILABLE if accepted else tokens.samples,
    )


def _metric_usage(
    selection: Selection, points: Iterable[MetricPoint], window: Interval
) -> Iterator[MetricUsage]:
    owners: dict[str, list[MetricPoint]] = defaultdict(list)
    for point in points:
        if _matches(selection, point):
            owners[point.evidence.owner].append(point)
    for readings in owners.values():
        yield from account_metrics(readings, window, preferred={})


def _aggregates(
    selection: Selection, summaries: list[Activity], points: Iterable[MetricPoint]
) -> tuple[_Aggregates, _Aggregates, bool]:
    start, end = _ns(selection.window.start), _ns(selection.window.end)
    window = Interval(start, max(end, start + 1))
    aggregates: _Aggregates = {}
    for activity in sorted(summaries, key=lambda item: item.id):
        scope = _scope(activity.evidence, activity.fact.dimensions)
        for name in UsageResult.model_fields:
            value = getattr(activity.fact.usage, name)
            if isinstance(value, int):
                aggregates.setdefault(name, []).append((scope, window, value))

    metrics: _Aggregates = {}
    partial = False
    if end > start:
        for metric in _metric_usage(selection, points, window):
            name = metric.stream.measure.value.replace(".", "_")
            partial |= metric.partial
            for item in metric.contributions:
                scope = _scope(item.evidence[0], metric.stream.dimensions)
                metrics.setdefault(name, []).append((scope, item.interval, item.tokens))
    return aggregates, metrics, partial


def _partition(
    selection: Selection, activities: Iterable[Activity]
) -> tuple[list[Activity], list[Activity], bool]:
    requests: list[Activity] = []
    summaries: list[Activity] = []
    uncertain = False
    for activity in activities:
        fact = activity.fact
        if not selection.matches(activity) or fact.kind is Kind.FETCH_RESPONSE:
            continue
        if fact.kind not in _REQUESTS and fact.usage == _EMPTY:
            continue
        if any(
            key == "umbod.diagnostic"
            and value in {"ambiguous_identity", "ambiguous_alias"}
            for key, value in fact.dimensions
        ):
            uncertain = True
            continue
        (requests if fact.kind in _REQUESTS else summaries).append(activity)
    return requests, summaries, uncertain


def usage_query(
    selection: Selection, activities: Iterable[Activity], points: Iterable[MetricPoint]
) -> UsageResult:
    requests, summaries, uncertain = _partition(selection, activities)
    aggregates, metrics, partial = _aggregates(selection, summaries, points)
    result = summarize_usage(
        (item.fact.usage for item in requests),
        uncertain_overlap=uncertain or partial or bool(aggregates or metrics),
    )
    updates: dict[str, Tokens] = {}
    for name in aggregates.keys() | metrics.keys():
        preferred = [
            _scope(item.evidence, item.fact.dimensions)
            for item in requests
            if getattr(item.fact.usage, name) is not UNAVAILABLE
        ]
        updates[name] = _combine(
            getattr(result, name),
            preferred,
            aggregates.get(name, []),
            metrics.get(name, []),
        )
    return result.model_copy(update=updates)
