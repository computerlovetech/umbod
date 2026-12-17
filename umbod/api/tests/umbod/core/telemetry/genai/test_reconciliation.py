from dataclasses import replace
from functools import reduce
from itertools import permutations

import pytest

from umbod.core.telemetry.genai import UNAVAILABLE, Activity, Evidence, Harness, Outcome, Span, map_span
from umbod.core.telemetry.genai.reconciliation import reconcile


def _activity(start: int, attributes: dict[str, object]) -> Activity:
    source = Evidence("owner", "instance", Harness("codex", "Codex", "cli", ""), "1", 0, 100, "", "")
    span = Span("a" * 32, "b" * 16, "", start, 20, "ok", {"gen_ai.operation.name": "chat", **attributes})
    result = map_span(source, span, {})
    assert isinstance(result, Activity)
    return result


def test_repeated_and_late_evidence_preserves_known_zero_without_adding_usage() -> None:
    start = _activity(10, {"gen_ai.usage.input_tokens": 0})
    finish = _activity(0, {"gen_ai.usage.output_tokens": 7})
    results = {reduce(reconcile, order) for order in permutations((start, finish, finish))}
    assert len(results) == 1
    merged = results.pop()
    assert merged.time_basis == "start"
    assert (merged.event_ns, merged.duration_ns, merged.end_ns) == (10, 10, 20)
    assert merged.fact.usage.total_tokens == 7


def test_conflicting_measurements_and_dimensions_are_not_reinstated_by_retries() -> None:
    first = _activity(10, {"gen_ai.usage.input_tokens": 4, "gen_ai.request.model": "one"})
    second = _activity(10, {"gen_ai.usage.input_tokens": 8, "gen_ai.request.model": "two"})
    for order in permutations((first, second, first)):
        result = reduce(reconcile, order).fact
        assert result.usage.input_tokens is UNAVAILABLE
        assert "gen_ai.request.model" not in dict(result.dimensions)
        assert ("umbod.measure.conflict", "input_tokens") in result.dimensions
        assert ("umbod.dimension.conflict", "gen_ai.request.model") in result.dimensions


def test_conflicting_explicit_outcomes_stay_unknown_despite_generic_ok() -> None:
    generic = _activity(10, {})
    explicit = replace(generic.fact, dimensions=generic.fact.dimensions + (("umbod.outcome.authority", "explicit"),))
    success = replace(generic, fact=explicit)
    failure = replace(generic, fact=replace(explicit, outcome=Outcome.ERROR))
    for order in permutations((generic, success, failure)):
        result = reduce(reconcile, order).fact
        assert result.outcome is Outcome.UNKNOWN
        assert ("umbod.diagnostic", "outcome_conflict") in result.dimensions


def test_cannot_reconcile_distinct_identities() -> None:
    first = _activity(10, {})
    with pytest.raises(ValueError, match="Incompatible operation identities"):
        reconcile(first, replace(first, id="other"))
