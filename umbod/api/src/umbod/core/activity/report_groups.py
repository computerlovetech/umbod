from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from json import dumps

from umbod.core.telemetry.genai import Activity, Harness, Kind
from umbod.core.telemetry.genai.metrics import MetricPoint
from umbod.core.telemetry.reporting import Dimension, Selection, Window

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_UNKNOWN = "__unknown__"
type Scope = tuple[tuple[str, str], ...]


def instant(ns: int) -> datetime:
    return _EPOCH + timedelta(microseconds=ns // 1000)


@dataclass(slots=True)
class Bucket:
    activities: list[Activity] = field(default_factory=list)
    points: list[MetricPoint] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Row:
    key: str
    label: str
    filters: dict[str, str]
    selection: Selection
    bucket: Bucket


def _scope(
    dimension: Dimension, harness: Harness, labels: dict[str, str], operation: str
) -> Scope:
    family = ("harness", harness.family)
    model = labels.get("gen_ai.request.model", "")
    provider = labels.get("gen_ai.provider.name", _UNKNOWN if model else "")
    match dimension:
        case Dimension.HARNESS:
            return (family,)
        case Dimension.VARIANT if harness.variant:
            return (family, ("variant", harness.variant))
        case Dimension.PROVIDER if provider:
            return (("provider", provider),)
        case Dimension.MODEL if model:
            return (("provider", provider), ("model", model))
        case Dimension.OPERATION if operation in Kind:
            return (("operation", operation),)
        case Dimension.AGENT if "gen_ai.agent.id" in labels:
            return (family, ("agent", labels["gen_ai.agent.id"]))
        case Dimension.TOOL if (
            operation == Kind.EXECUTE_TOOL and "gen_ai.tool.name" in labels
        ):
            return (("operation", operation), ("tool", labels["gen_ai.tool.name"]))
        case _:
            return ()


def _days(
    selection: Selection,
    activities: tuple[Activity, ...],
    points: tuple[MetricPoint, ...],
) -> Iterator[Row]:
    window = selection.window
    days: dict[str, Bucket] = defaultdict(Bucket)
    for activity in activities:
        days[instant(activity.event_ns).date().isoformat()].activities.append(activity)
    start = window.start
    while start < window.end:
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
        end = window.end if start.date() == window.end.date() else midnight + timedelta(days=1)
        key = start.date().isoformat()
        if points or key in days:
            bucket = days.pop(key, Bucket())
            bucket.points.extend(points)
            yield Row(
                key,
                key,
                {"from": start.isoformat(), "to": end.isoformat()},
                Selection(
                    owner=selection.owner,
                    filters=selection.filters,
                    window=Window(start=start, end=end),
                ),
                bucket,
            )
        start = end


def _label(dimension: Dimension, scope: Scope, bucket: Bucket) -> str:
    value = scope[-1][1]
    if dimension is Dimension.HARNESS:
        return min(
            item.evidence.harness.display_name or value
            for item in bucket.activities + bucket.points
        )
    if dimension is Dimension.AGENT:
        names = {
            dict(item.fact.dimensions).get("gen_ai.agent.name", value)
            for item in bucket.activities
        }
        return names.pop() if len(names) == 1 else value
    if dimension is Dimension.PROVIDER and value == _UNKNOWN:
        return "Unknown"
    return value


def _activity_scope(dimension: Dimension, activity: Activity) -> Scope:
    fact = activity.fact
    if dimension is Dimension.OUTCOME:
        return (("outcome", fact.outcome.value),)
    return _scope(
        dimension, activity.evidence.harness, dict(fact.dimensions), fact.kind.value
    )


def rows(
    selection: Selection,
    activities: tuple[Activity, ...],
    points: tuple[MetricPoint, ...],
    dimension: Dimension,
) -> Iterator[Row]:
    if dimension is Dimension.DAY:
        yield from _days(selection, activities, points)
        return
    buckets: dict[Scope, Bucket] = defaultdict(Bucket)
    for activity in activities:
        if scope := _activity_scope(dimension, activity):
            buckets[scope].activities.append(activity)
    if dimension not in {Dimension.TOOL, Dimension.AGENT, Dimension.OUTCOME}:
        for point in points:
            labels = dict(point.stream.dimensions)
            scope = _scope(
                dimension,
                point.evidence.harness,
                labels,
                labels.get("gen_ai.operation.name", ""),
            )
            if scope:
                buckets[scope].points.append(point)
    for scope, bucket in buckets.items():
        key = scope[0][1] if len(scope) == 1 else dumps(scope, separators=(",", ":"))
        yield Row(key, _label(dimension, scope, bucket), dict(scope), selection, bucket)
