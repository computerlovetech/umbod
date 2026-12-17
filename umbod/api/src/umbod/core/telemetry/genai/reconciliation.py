from dataclasses import fields, replace

from .models import Activity, Fact, Outcome
from .usage import UNAVAILABLE, ModalityUsage, TokenCount, Usage

_TIME_PRIORITY = {"start": 0, "event": 1, "observed": 2, "receipt": 3}
_EXPLICIT = ("umbod.outcome.authority", "explicit")
_CONFLICT = ("umbod.diagnostic", "outcome_conflict")


def _outcome_rank(fact: Fact) -> int:
    if fact.outcome == Outcome.UNKNOWN and _CONFLICT not in fact.dimensions:
        return 0
    return 2 if _EXPLICIT in fact.dimensions else 1


def _outcome(left: Fact, right: Fact, dimensions: set[tuple[str, str]]) -> Outcome:
    rank = max(_outcome_rank(left), _outcome_rank(right))
    if rank == 2:
        dimensions.add(_EXPLICIT)
    if not rank:
        return Outcome.UNKNOWN
    outcomes = {fact.outcome for fact in (left, right) if _outcome_rank(fact) == rank}
    if len(outcomes) > 1 or Outcome.UNKNOWN in outcomes:
        dimensions.add(_CONFLICT)
        return Outcome.UNKNOWN
    return outcomes.pop()


def _measure(key: str, left: TokenCount, right: TokenCount, dimensions: set[tuple[str, str]]) -> TokenCount:
    conflict = ("umbod.measure.conflict", key)
    values = {value for value in (left, right) if isinstance(value, int)}
    if conflict in dimensions or len(values) > 1:
        dimensions.add(conflict)
        return UNAVAILABLE
    return values.pop() if values else UNAVAILABLE


def _usage[T: (Usage, ModalityUsage)](left: T, right: T, prefix: str, dimensions: set[tuple[str, str]]) -> T:
    merged = {}
    for field in fields(left):
        a, b = getattr(left, field.name), getattr(right, field.name)
        name = prefix + field.name
        if isinstance(a, ModalityUsage):
            merged[field.name] = _usage(a, b, name + ".", dimensions)
        else:
            merged[field.name] = _measure(name, a, b, dimensions)
    return replace(left, **merged)


def _dimensions(left: Fact, right: Fact) -> set[tuple[str, str]]:
    pairs = set(left.dimensions) | set(right.dimensions)
    pairs.difference_update((_EXPLICIT, _CONFLICT))
    grouped: dict[str, set[str]] = {}
    for key, value in pairs:
        if key not in ("umbod.diagnostic", "umbod.operation.alias", "umbod.measure.conflict", "umbod.dimension.conflict"):
            grouped.setdefault(key, set()).add(value)
    for key, values in grouped.items():
        conflict = ("umbod.dimension.conflict", key)
        if len(values) > 1 or conflict in pairs:
            pairs.difference_update((key, value) for value in values)
            pairs.add(conflict)
    return pairs


def reconcile(left: Activity, right: Activity) -> Activity:
    if (left.id, left.fact.kind) != (right.id, right.fact.kind):
        raise ValueError("Incompatible operation identities")
    primary = min((left, right), key=lambda item: (
        _TIME_PRIORITY[item.time_basis], item.event_ns, item.adapter_version,
    ))
    dimensions = _dimensions(left.fact, right.fact)
    outcome = _outcome(left.fact, right.fact, dimensions)
    usage = _usage(left.fact.usage, right.fact.usage, "", dimensions)
    duration = _measure("duration_ns", left.duration_ns, right.duration_ns, dimensions)
    end = _measure("end_ns", left.end_ns, right.end_ns, dimensions)
    fact = Fact(primary.fact.kind, outcome, tuple(sorted(dimensions)), usage)
    return replace(primary, fact=fact, duration_ns=duration, end_ns=end)
