from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace

from .models import Activity
from .reconciliation import reconcile


def _compatible(span: Activity, execution: Activity) -> bool:
    source = span.evidence
    target = execution.evidence
    if (
        source.owner != target.owner
        or not source.instance.strip()
        or source.instance != target.instance
        or source.harness.family != target.harness.family
        or span.fact.kind != execution.fact.kind
    ):
        return False
    conversations = {
        value
        for activity in (span, execution)
        for key, value in activity.fact.dimensions
        if key == "gen_ai.conversation.id"
    }
    return len(conversations) <= 1 and all(
        ("umbod.dimension.conflict", "gen_ai.conversation.id")
        not in item.fact.dimensions
        for item in (span, execution)
    )


def _ambiguous(activity: Activity) -> Activity:
    dimensions = set(activity.fact.dimensions)
    dimensions.add(("umbod.diagnostic", "ambiguous_alias"))
    return replace(
        activity, fact=replace(activity.fact, dimensions=tuple(sorted(dimensions)))
    )


def resolve_aliases(facts: Iterable[Activity]) -> tuple[Activity, ...]:
    operations: dict[str, Activity] = {}
    claims: dict[str, set[str]] = defaultdict(set)
    for fact in facts:
        if fact.id in operations:
            raise ValueError("Expected one fact per primary identity")
        operations[fact.id] = fact
        for key, alias in fact.fact.dimensions:
            if key == "umbod.operation.alias":
                claims[alias].add(fact.id)
    executions = set().union(*claims.values())
    for alias, candidates in sorted(claims.items()):
        if alias not in operations or alias in executions:
            continue
        span = operations[alias]
        if len(candidates) != 1:
            operations[alias] = _ambiguous(span)
            continue
        (target,) = candidates
        execution = operations[target]
        if not _compatible(span, execution):
            operations[alias] = _ambiguous(span)
            continue
        operations[target] = reconcile(execution, replace(span, id=target))
        del operations[alias]
    return tuple(operations[key] for key in sorted(operations))
