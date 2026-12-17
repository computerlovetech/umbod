from collections import Counter
from dataclasses import replace

import pytest

from umbod.core.telemetry.genai import (
    GENAI_REVISION,
    HERMES,
    UNAVAILABLE,
    Activity,
    Disposition,
    Evidence,
    Fact,
    Harness,
    Kind,
    Outcome,
    Span,
    SpanAdapter,
    map_span,
)
from umbod.core.telemetry.genai.usage import standard_usage

_HERMES = Harness("hermes", "Hermes", "gateway", "1")
_SOURCE = Evidence("owner", "instance", _HERMES, "receipt", 0, 100, "", "")
_ADAPTERS = {"hermes": HERMES}


def _span(operation: str, attributes: dict[str, object]) -> Span:
    return Span(
        "a" * 32,
        "b" * 16,
        "",
        10,
        12,
        "ok",
        {"gen_ai.operation.name": operation, **attributes},
    )


def test_conversation_preserves_skill_and_usage_semantics_across_repeated_mapping() -> (
    None
):
    spans = [
        _span("invoke_agent", {"gen_ai.agent.id": "reviewer"}),
        _span(
            "chat",
            {
                "gen_ai.usage.input_tokens": 100,
                "gen_ai.usage.cache_read.input_tokens": 40,
                "gen_ai.usage.output_tokens": 20,
                "gen_ai.usage.reasoning.output_tokens": 5,
            },
        ),
        _span(
            "execute_tool",
            {"gen_ai.tool.name": "load_skill", "gen_ai.skill.name": "review"},
        ),
        _span(
            "execute_tool",
            {
                "gen_ai.tool.name": "read_skill_resource",
                "gen_ai.skill.name": "review",
                "gen_ai.skill.resource.name": "guide",
            },
        ),
        _span("execute_tool", {"tool.name": "edit", "hermes.tool.outcome": "blocked"}),
    ]
    records = [
        replace(
            span,
            span_id=f"{index:016x}",
            attributes={**span.attributes, "gen_ai.conversation.id": "one"},
        )
        for index, span in enumerate(spans, 1)
    ]
    results = [map_span(_SOURCE, span, _ADAPTERS) for span in records]
    assert results == [map_span(_SOURCE, span, _ADAPTERS) for span in records]
    facts = [result.fact for result in results if isinstance(result, Activity)]
    assert Counter(fact.kind for fact in facts) == {
        Kind.INVOKE_AGENT: 1,
        Kind.CHAT: 1,
        Kind.EXECUTE_TOOL: 3,
    }
    assert all(("gen_ai.conversation.id", "one") in fact.dimensions for fact in facts)
    assert sum(fact.is_skill_load for fact in facts) == 1
    assert facts[1].usage.total_tokens == 120
    assert facts[-1].outcome == Outcome.BLOCKED
    assert ("gen_ai.tool.name", "edit") in facts[-1].dimensions


@pytest.mark.parametrize(
    "operation",
    ["", "retrieval", "user_speech", "create_memory", "umbod.permission", "tools/call"],
)
def test_name_proposal_or_unsupported_operation_does_not_assert_execution(
    operation: str,
) -> None:
    span = _span(
        operation, {"gen_ai.tool.name": "edit", "gen_ai.tool.call.id": "proposal"}
    )
    assert map_span(_SOURCE, span, _ADAPTERS) is Disposition.UNMAPPED


def test_retained_identity_survives_retries_but_not_scope_changes() -> None:
    span = _span("execute_tool", {"gen_ai.tool.name": "read"})
    sources = [
        _SOURCE,
        replace(_SOURCE, receipt_id="retry"),
        replace(_SOURCE, instance="another"),
        replace(_SOURCE, owner="another"),
        replace(_SOURCE, harness=Harness("other", "Other", "", "")),
    ]
    results = [map_span(source, span, _ADAPTERS) for source in sources]
    ids = [result.id for result in results if isinstance(result, Activity)]
    assert ids[0] == ids[1]
    assert len(set(ids)) == 4


def test_generic_span_keeps_only_safe_dimensions_and_does_not_invent_conversation_or_success() -> (
    None
):
    span = _span(
        "execute_tool",
        {
            "gen_ai.tool.name": "read",
            "gen_ai.tool.call.arguments": "sensitive",
            "gen_ai.tool.call.result": "sensitive",
            "hermes.session_id": "sensitive",
            "hermes.tool.outcome": "success",
            "owner": "forged",
        },
    )
    result = map_span(_SOURCE, replace(span, start_ns=0, status="unset"), {})
    assert isinstance(result, Activity)
    assert result.evidence.owner == "owner"
    assert result.fact.outcome is Outcome.UNKNOWN
    assert result.conversation_id is UNAVAILABLE
    assert result.end_ns == span.end_ns
    assert result.duration_ns is UNAVAILABLE
    assert result.event_ns == _SOURCE.receipt_ns
    assert result.time_basis == "receipt"
    assert result.adapter_version.startswith(GENAI_REVISION)
    assert dict(result.fact.dimensions) == {
        "gen_ai.tool.name": "read",
        "trace_id": span.trace_id,
        "span_id": span.span_id,
    }


@pytest.mark.parametrize("status", ["blocked", "timed_out", "cancelled", "error"])
def test_hermes_terminal_outcome_overrides_ok_span(status: str) -> None:
    span = _span(
        "execute_tool", {"hermes.tool.outcome": status, "hermes.session_id": "session"}
    )
    result = map_span(_SOURCE, span, _ADAPTERS)
    assert isinstance(result, Activity)
    assert result.fact.outcome.value == status
    assert ("gen_ai.conversation.id", "session") in result.fact.dimensions


def test_declared_kind_does_not_discard_producer_outcome() -> None:
    span = _span(
        "execute_tool",
        {"umbod.activity.kind": "file_edit", "hermes.tool.outcome": "blocked"},
    )
    result = map_span(_SOURCE, span, _ADAPTERS)
    assert isinstance(result, Activity)
    assert result.fact.outcome is Outcome.BLOCKED


def test_conflicting_status_is_distinct_from_missing_outcome() -> None:
    result = map_span(_SOURCE, _span("chat", {"error.type": "timeout"}), _ADAPTERS)
    assert isinstance(result, Activity)
    assert result.fact.outcome is Outcome.UNKNOWN
    assert ("umbod.diagnostic", "outcome_conflict") in result.fact.dimensions


def test_declaration_precedes_producer_and_generic_interpretation() -> None:
    span = _span(
        "execute_tool",
        {
            "umbod.activity.kind": "file_edit",
            "umbod.activity.outcome": "failure",
            "hermes.tool.outcome": "blocked",
        },
    )
    result = map_span(_SOURCE, span, _ADAPTERS)
    assert isinstance(result, Activity)
    assert result.fact.outcome is Outcome.ERROR
    assert ("umbod.tool.refinement", "file_edit") in result.fact.dimensions


def test_conversation_identity_requires_reliable_scope_and_partitions_same_external_id() -> (
    None
):
    span = _span("chat", {"gen_ai.conversation.id": "shared"})
    sources = (
        _SOURCE,
        replace(_SOURCE, harness=Harness("other", "Other", "", "")),
        replace(_SOURCE, owner="other"),
        replace(_SOURCE, instance="other"),
        replace(_SOURCE, instance=""),
    )
    results = [map_span(source, span, _ADAPTERS) for source in sources]
    keys = [
        result.conversation_id for result in results if isinstance(result, Activity)
    ]
    assert len(set(keys)) == 5
    assert keys[-1] is UNAVAILABLE


def test_invalid_trace_identity_does_not_create_an_operation() -> None:
    span = replace(_span("chat", {}), trace_id="0" * 32)
    assert map_span(_SOURCE, span, _ADAPTERS) is Disposition.FAILED


def test_new_adapter_maps_previously_unrecognized_evidence() -> None:
    def custom_tool(span: Span) -> Fact:
        return Fact(
            Kind.EXECUTE_TOOL, Outcome.UNKNOWN, (), standard_usage(span.attributes)
        )

    evidence = replace(_SOURCE, harness=Harness("fourth", "Fourth", "", ""))
    span = _span("custom_execution", {})
    assert map_span(evidence, span, _ADAPTERS) is Disposition.UNMAPPED
    result = map_span(evidence, span, {"fourth": SpanAdapter("fourth:1", custom_tool)})
    assert isinstance(result, Activity)
    assert result.fact.kind is Kind.EXECUTE_TOOL
    assert result.evidence.harness.family == "fourth"


@pytest.mark.parametrize("disposition", [Disposition.FAILED, Disposition.NON_ACTIVITY])
def test_terminal_adapter_result_does_not_fall_through(
    disposition: Disposition,
) -> None:
    def classify(span: Span) -> Disposition:
        return disposition

    span = _span("chat", {})
    assert (
        map_span(_SOURCE, span, {"hermes": SpanAdapter("custom:1", classify)})
        is disposition
    )
