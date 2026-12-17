from dataclasses import replace
from itertools import permutations

import pytest

from umbod.core.telemetry.genai.aliases import resolve_aliases
from umbod.core.telemetry.genai.correlation import operation_identity
from umbod.core.telemetry.genai.mapping import map_span
from umbod.core.telemetry.genai.models import (
    Activity,
    Evidence,
    Fact,
    Harness,
    Kind,
    Outcome,
    Span,
)
from umbod.core.telemetry.genai.usage import UNAVAILABLE, standard_usage

_SOURCE = Evidence(
    "owner", "instance", Harness("codex", "Codex", "", ""), "receipt", 0, 100, "", ""
)
_TRACE = {"trace_id": "a" * 32, "span_id": "b" * 16}
_CALL = {"conversation_id": "conversation", "call_id": "call"}


def _log(source: Evidence = _SOURCE, kind: Kind = Kind.EXECUTE_TOOL) -> Activity:
    return Activity(
        source.scoped_id("log", source.receipt_id, str(source.position)),
        source,
        100,
        "event",
        UNAVAILABLE,
        UNAVAILABLE,
        "adapter",
        Fact(
            kind, Outcome.SUCCESS, (("gen_ai.tool.name", "read"),), standard_usage({})
        ),
    )


def test_alias_claims_are_reversible_and_independent_of_arrival_order() -> None:
    span = replace(_log(), id="span", time_basis="start", event_ns=75)
    fact = replace(_log().fact, dimensions=(("umbod.operation.alias", "span"),))
    execution = replace(_log(), id="execution", fact=fact)
    rival = replace(execution, id="rival")
    for pair in permutations((span, execution)):
        merged, = resolve_aliases(pair)
        assert merged.id == execution.id
        assert merged.event_ns == 75
    for order in permutations((span, execution, rival)):
        first, second, contested = resolve_aliases(order)
        assert (first, second) == (execution, rival)
        assert ("umbod.diagnostic", "ambiguous_alias") in contested.fact.dimensions


@pytest.mark.parametrize("source", [replace(_SOURCE, owner="other"), replace(_SOURCE, instance="other")])
def test_alias_cannot_cross_scope_even_if_a_stored_claim_matches(source: Evidence) -> None:
    span = replace(_log(source), id="span")
    fact = replace(_log().fact, dimensions=(("umbod.operation.alias", "span"),))
    execution = replace(_log(), id="execution", fact=fact)
    assert len(resolve_aliases((execution, span))) == 2


def test_span_bridges_separate_log_and_trace_evidence_across_receipts() -> None:
    span = Span(
        _TRACE["trace_id"],
        _TRACE["span_id"],
        "",
        90,
        100,
        "error",
        {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.conversation.id": "conversation",
            "gen_ai.tool.call.id": "call",
        },
    )
    mapped = map_span(replace(_SOURCE, receipt_id="later"), span, {})
    assert isinstance(mapped, Activity)
    bridge = operation_identity(mapped, _TRACE)
    log = operation_identity(_log(), {**_CALL, "trace_id": "", "span_id": ""})
    trace = operation_identity(_log(), _TRACE)
    assert not any(item.ambiguous for item in (bridge, log, trace))
    assert bridge.operation_id == log.operation_id
    assert bridge.aliases == (trace.operation_id,)
    assert operation_identity(mapped, {}) == bridge


@pytest.mark.parametrize(
    "source",
    [
        replace(_SOURCE, owner="other"),
        replace(_SOURCE, instance="other"),
        replace(_SOURCE, harness=Harness("claude", "Claude", "", "")),
    ],
)
def test_primary_and_alias_partition_by_authenticated_scope(source: Evidence) -> None:
    attributes = {**_CALL, **_TRACE, "owner": "forged", "service.instance.id": "forged"}
    first = operation_identity(_log(), attributes)
    second = operation_identity(_log(source), attributes)
    assert first.operation_id != second.operation_id
    assert first.aliases != second.aliases


def test_request_attempts_remain_distinct_even_with_same_span() -> None:
    activity = _log(kind=Kind.MODEL_REQUEST)
    attributes = {**_TRACE, "conversation.id": "conversation", "request.id": "request"}
    first = operation_identity(activity, {**attributes, "attempt": 0})
    retry = operation_identity(activity, {**attributes, "attempt": 1})
    assert not first.ambiguous and not retry.ambiguous
    assert first.operation_id != retry.operation_id
    assert first.aliases != retry.aliases
    assert retry == operation_identity(activity, {**attributes, "attempt": "1"})


@pytest.mark.parametrize(
    "change",
    [{"conversation_id": "other"}, {"call_id": "other"}, {"attempt": 2}],
)
def test_execution_scope_changes_identity(change: dict[str, object]) -> None:
    assert operation_identity(_log(), _CALL) != operation_identity(
        _log(), {**_CALL, **change}
    )


@pytest.mark.parametrize(
    "attributes",
    [
        {},
        {"call_id": "call"},
        {"session.id": "session", "tool_call_id": "call"},
        {"trace_id": "a" * 32},
        {**_TRACE, "span_id": "0" * 16},
        {**_TRACE, "trace_id": "malformed"},
        {**_TRACE, **_CALL, "tool_call_id": "different"},
        {**_TRACE, **_CALL, "conversation.id": "different"},
        {**_TRACE, **_CALL, "attempt": True},
    ],
)
def test_unresolved_evidence_is_isolated_by_receipt_position(
    attributes: dict[str, object],
) -> None:
    identity = operation_identity(_log(), attributes)
    assert identity.ambiguous and not identity.aliases
    assert identity == operation_identity(_log(), attributes)
    assert identity != operation_identity(
        _log(replace(_SOURCE, position=1)), attributes
    )
    assert identity != operation_identity(
        _log(replace(_SOURCE, receipt_id="later")), attributes
    )


def test_missing_instance_requires_a_valid_span_for_cross_batch_deduplication() -> None:
    source = replace(_SOURCE, instance="")
    assert operation_identity(_log(source), _CALL).ambiguous
    first = operation_identity(_log(source), {**_TRACE, **_CALL})
    repeated = operation_identity(_log(replace(source, receipt_id="later")), _TRACE)
    assert not first.ambiguous
    assert repeated == first


def test_hermes_conflicting_session_aliases_do_not_join_even_with_span() -> None:
    source = replace(_SOURCE, harness=Harness("hermes", "Hermes", "", ""))
    attributes = {"gen_ai.tool.call.id": "call", "hermes.session_id": "session"}
    assert not operation_identity(_log(source), attributes).ambiguous
    conflict = operation_identity(
        _log(source), {**attributes, **_TRACE, "session.id": "other"}
    )
    assert conflict.ambiguous and not conflict.aliases


def test_permission_is_not_an_execution_even_with_same_call_and_span() -> None:
    attributes = {**_CALL, **_TRACE}
    tool = operation_identity(_log(), attributes)
    permission = operation_identity(_log(kind=Kind.PERMISSION), attributes)
    assert permission.operation_id not in (tool.operation_id, *tool.aliases)
