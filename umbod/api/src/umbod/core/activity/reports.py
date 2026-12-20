from collections import Counter, defaultdict
from collections.abc import Iterable
from itertools import chain

from umbod.core.telemetry.genai import (
    UNAVAILABLE,
    Activity,
    Harness as Identity,
    Kind,
    Outcome,
)
from umbod.core.telemetry.genai.metrics import MetricPoint
from umbod.core.telemetry.reporting import (
    Coverage,
    Dimension,
    Samples,
    Selection,
    summarize_usage,
)
from umbod.core.telemetry.reporting.usage_query import usage_query

from .report_groups import instant, rows
from .report_models import (
    Conversation,
    Group,
    Harness,
    Measure,
    Operation,
    Outcomes,
    Totals,
    Usage,
)

__all__ = [
    "Conversation",
    "Group",
    "Harness",
    "Operation",
    "Totals",
    "Usage",
    "conversations",
    "groups",
    "harnesses",
    "operation",
    "totals",
    "usage",
]

_EXTENSIONS = {Kind.PERMISSION, Kind.SKILL_ACTIVATION, Kind.USAGE, Kind.COST}


def _descriptor(identities: set[Identity]) -> Harness:
    family = next(iter(identities)).family
    versions = {item.version for item in identities if item.version.strip()}
    return Harness(
        id=family,
        display_name=min(
            (item.display_name for item in identities if item.display_name.strip()),
            default=family,
        ),
        variants=tuple(
            sorted({item.variant for item in identities if item.variant.strip()})
        ),
        version=versions.pop() if len(versions) == 1 else None,
        icon_key=None,
        supported_dimensions=None,
    )


def harnesses(
    activities: tuple[Activity, ...], points: tuple[MetricPoint, ...]
) -> tuple[Harness, ...]:
    families: dict[str, set[Identity]] = defaultdict(set)
    for item in chain(activities, points):
        identity = item.evidence.harness
        families[identity.family].add(identity)
    return tuple(_descriptor(families[key]) for key in sorted(families))


def _parent_id(activity: Activity, labels: dict[str, str]) -> str | None:
    trace = labels.get("trace_id")
    parent = labels.get("parent_span_id")
    if not activity.evidence.instance.strip() or not trace or not parent:
        return None
    return activity.evidence.scoped_id("span", trace, parent)


def operation(activity: Activity) -> Operation:
    labels = dict(activity.fact.dimensions)
    evidence = activity.evidence
    conversation = activity.conversation_id
    return Operation(
        id=activity.id,
        harness=_descriptor({evidence.harness}),
        kind=activity.fact.kind,
        event_time=instant(activity.event_ns),
        time_basis=activity.time_basis,
        outcome=activity.fact.outcome,
        variant=evidence.harness.variant or None,
        conversation_id=conversation if isinstance(conversation, str) else None,
        agent=labels.get("gen_ai.agent.id"),
        provider=labels.get("gen_ai.provider.name"),
        model=labels.get("gen_ai.request.model"),
        response_model=labels.get("gen_ai.response.model"),
        tool=labels.get("gen_ai.tool.name"),
        duration_ms=activity.duration_ns / 1_000_000
        if isinstance(activity.duration_ns, int)
        else None,
        parent_id=_parent_id(activity, labels),
    )


def usage(activity: Activity) -> Usage:
    result = summarize_usage(
        (activity.fact.usage,), uncertain_overlap=False
    )
    return Usage.from_result(result)


def _duration(operations: tuple[Activity, ...]) -> Measure:
    values = [
        item.duration_ns for item in operations if isinstance(item.duration_ns, int)
    ]
    samples = Samples(known=len(values), eligible=len(operations))
    coverage = Coverage.UNAVAILABLE
    if values:
        coverage = (
            Coverage.COMPLETE if samples.known == samples.eligible else Coverage.PARTIAL
        )
    return Measure(
        value=sum(values) / len(values) / 1_000_000 if values else None,
        unit="ms",
        coverage=coverage,
        samples=samples,
    )


def _selected(
    selection: Selection, activities: tuple[Activity, ...]
) -> tuple[Activity, ...]:
    return tuple(
        {
            (item.evidence.owner, item.id): item
            for item in activities
            if selection.matches(item)
        }.values()
    )


def _totals(
    selection: Selection, selected: tuple[Activity, ...], points: Iterable[MetricPoint]
) -> Totals:
    operations = tuple(item for item in selected if item.fact.kind not in _EXTENSIONS)
    counts = Counter(item.fact.outcome for item in operations)
    outcomes = Outcomes(
        success=counts[Outcome.SUCCESS],
        error=counts[Outcome.ERROR],
        blocked=counts[Outcome.BLOCKED],
        cancelled=counts[Outcome.CANCELLED],
        timed_out=counts[Outcome.TIMED_OUT],
        unknown=counts[Outcome.UNKNOWN],
    )
    kinds = Counter(item.fact.kind for item in selected)
    return Totals(
        operations=len(operations),
        conversations=len({item.conversation_id for item in selected} - {UNAVAILABLE}),
        agent_invocations=kinds[Kind.INVOKE_AGENT],
        tool_executions=kinds[Kind.EXECUTE_TOOL],
        skill_activations=kinds[Kind.SKILL_ACTIVATION]
        + sum(item.fact.is_skill_load for item in operations),
        permissions=kinds[Kind.PERMISSION],
        outcomes=outcomes,
        failure_rate=outcomes.failure_rate,
        duration_ms=_duration(operations),
        usage=Usage.from_result(usage_query(selection, selected, points)),
    )


def totals(
    selection: Selection,
    activities: tuple[Activity, ...],
    points: tuple[MetricPoint, ...],
) -> Totals:
    return _totals(selection, _selected(selection, activities), points)


def groups(
    selection: Selection,
    activities: tuple[Activity, ...],
    points: tuple[MetricPoint, ...],
    dimension: Dimension,
) -> tuple[Group, ...]:
    selected = _selected(selection, activities)
    owned = tuple(
        point for point in points if selection.owner.includes(point.evidence.owner)
    )
    result: list[Group] = []
    for row in rows(selection, selected, owned, dimension):
        bucket = row.bucket
        summary = _totals(row.selection, tuple(bucket.activities), bucket.points)
        if not bucket.activities and not summary.usage.observed:
            continue
        result.append(
            Group(key=row.key, label=row.label, filters=row.filters, totals=summary)
        )
    if dimension is Dimension.DAY:
        return tuple(result)
    return tuple(
        sorted(result, key=lambda group: (-group.totals.operations, group.key))
    )


def conversations(
    selection: Selection, activities: tuple[Activity, ...]
) -> tuple[Conversation, ...]:
    matches: dict[str, list[Activity]] = defaultdict(list)
    for item in _selected(selection, activities):
        if isinstance(key := item.conversation_id, str):
            matches[key].append(item)
    result: list[Conversation] = []
    for key, items in sorted(matches.items()):
        harness = _descriptor({item.evidence.harness for item in items})
        result.append(
            Conversation(
                id=key,
                display_reference=key[:12],
                harness=harness,
                variant=harness.variants[0] if len(harness.variants) == 1 else None,
                first_seen_at=instant(min(item.event_ns for item in items)),
                last_seen_at=instant(max(item.event_ns for item in items)),
                totals=_totals(selection, tuple(items), ()),
            )
        )
    return tuple(sorted(result, key=lambda row: row.last_seen_at, reverse=True))
