import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import JsonValue

from umbod.core.telemetry.adapters.otlp_normalization import normalize_analytics_logs
from umbod.core.telemetry.analytics import UnownedLog
from umbod.core.telemetry.genai import (
    Activity,
    Disposition,
    Evidence,
    Fact,
    Harness,
    Kind,
    Outcome,
    map_log,
)
from umbod.core.telemetry.genai.producer import producer_fact
from umbod.core.telemetry.genai.usage import UNAVAILABLE
from umbod.core.telemetry.normalization import NormalizedLogRecord


def _records(payload: dict[str, JsonValue]) -> tuple[NormalizedLogRecord, ...]:
    batch = normalize_analytics_logs(
        payload, datetime(2026, 1, 1, tzinfo=UTC), UnownedLog(kind="unowned")
    )
    records = []
    for item in batch.records:
        assert isinstance(item.normalization, NormalizedLogRecord)
        records.append(item.normalization)
    return tuple(records)


def _fixture(name: str) -> tuple[NormalizedLogRecord, ...]:
    path = (
        Path(__file__).parents[3] / "rest" / "telemetry" / "fixtures" / f"{name}.json"
    )
    return _records(json.loads(path.read_text())["payload"])


def _record(event: str, attributes: dict[str, str]) -> NormalizedLogRecord:
    record = {
        "eventName": event,
        "attributes": [
            {"key": key, "value": {"stringValue": value}}
            for key, value in attributes.items()
        ],
    }
    return _records({"resourceLogs": [{"scopeLogs": [{"logRecords": [record]}]}]})[0]


def test_replaying_the_same_log_retains_identity_and_version() -> None:
    record = _fixture("codex_tool_result")[0]
    source = Evidence(
        "owner",
        "instance",
        Harness("codex", "Codex", "cli", ""),
        "receipt",
        0,
        100,
        "",
        "",
    )
    activity = map_log(source, record)
    assert isinstance(activity, Activity)
    assert activity == map_log(source, record)
    assert activity.adapter_version.endswith(":codex.events:2:1")
    assert activity.fact.kind is Kind.EXECUTE_TOOL
    assert activity.duration_ns == 12_000_000


def test_codex_patch_is_one_failed_execution_without_trace_or_source_data() -> None:
    result = producer_fact(_fixture("codex_tool_result")[0])
    assert isinstance(result, Fact)
    assert (result.kind, result.outcome) == (Kind.EXECUTE_TOOL, Outcome.ERROR)
    assert dict(result.dimensions) == {
        "gen_ai.tool.name": "apply_patch",
        "gen_ai.tool.call.id": "call-1",
        "umbod.tool.refinement": "file_edit",
    }


def test_claude_request_preserves_inclusive_usage_and_one_request_estimate() -> None:
    result = producer_fact(_fixture("claude_model_request")[0])
    assert isinstance(result, Fact)
    assert (result.kind, result.outcome) == (Kind.MODEL_REQUEST, Outcome.UNKNOWN)
    assert result.usage.input_tokens == 170
    assert result.usage.total_tokens == 190
    assert dict(result.dimensions) == {
        "gen_ai.request.model": "claude-sonnet-4-6",
        "umbod.model_request.scope": "terminal_request",
        "umbod.cost.amount": "0.0025",
        "umbod.cost.currency": "USD",
        "umbod.cost.origin": "producer_estimate",
        "umbod.cost.scope": "request",
    }


def test_codex_completion_usage_is_not_a_second_request_or_model_success() -> None:
    result = producer_fact(_fixture("codex_response_usage")[0])
    assert isinstance(result, Fact)
    assert (result.kind, result.outcome) == (Kind.USAGE, Outcome.UNKNOWN)
    assert result.usage.total_tokens == 1200
    assert result.usage.cache_read_input_tokens == 800
    assert result.usage.reasoning_output_tokens == 50
    assert dict(result.dimensions) == {"gen_ai.request.model": "gpt-5"}


def test_claude_activations_are_not_tool_executions_or_skill_loads() -> None:
    for record, trigger in zip(
        _fixture("claude_skill_activated"),
        ("explicit", "implicit", "nested"),
        strict=True,
    ):
        result = producer_fact(record)
        assert isinstance(result, Fact)
        assert result.kind == Kind.SKILL_ACTIVATION
        assert dict(result.dimensions) == {"umbod.skill_activation.trigger": trigger}


@pytest.mark.parametrize(
    "event,decision,expected",
    [
        ("codex.tool_decision", "denied", "reject"),
        ("codex.tool_decision", "timed_out", "timed_out"),
        ("claude_code.tool_decision", "accept", "accept"),
    ],
)
def test_decision_is_not_an_execution(event: str, decision: str, expected: str) -> None:
    result = producer_fact(_record(event, {"decision": decision, "call_id": "call-1"}))
    assert isinstance(result, Fact)
    assert (result.kind, result.outcome) == (Kind.PERMISSION, Outcome.UNKNOWN)
    assert dict(result.dimensions) == {
        "umbod.permission.decision": expected,
        "gen_ai.tool.call.id": "call-1",
    }


def test_valid_declaration_wins_without_exposing_sensitive_or_ambiguous_identifiers() -> (
    None
):
    result = producer_fact(
        _record(
            "codex.skill_invocation",
            {
                "umbod.activity.kind": "file_read",
                "umbod.activity.outcome": "success",
                "success": "false",
                "tool_name": "/private/file",
                "session_id": "session",
                "conversation_id": "conversation",
                "call_id": "one",
                "tool_call_id": "two",
            },
        )
    )
    assert isinstance(result, Fact)
    assert (result.kind, result.outcome) == (Kind.EXECUTE_TOOL, Outcome.SUCCESS)
    assert dict(result.dimensions) == {
        "gen_ai.conversation.id": "conversation",
        "umbod.tool.refinement": "file_read",
    }


def test_claude_terminal_error_does_not_infer_cost_or_usage() -> None:
    result = producer_fact(
        _record("claude_code.api_error", {"cost_usd": "1", "output_tokens": "30"})
    )
    assert isinstance(result, Fact)
    assert (result.kind, result.outcome) == (Kind.MODEL_REQUEST, Outcome.ERROR)
    assert result.usage.output_tokens is UNAVAILABLE
    assert dict(result.dimensions) == {"umbod.model_request.scope": "terminal_request"}


def test_codex_turn_cost_stays_at_turn_scope() -> None:
    result = producer_fact(
        _record("codex.turn_cost", {"usage.estimated_usd": "0.000000123456789"})
    )
    assert isinstance(result, Fact)
    assert result.kind == Kind.COST
    assert dict(result.dimensions)["umbod.cost.amount"] == "0.000000123456789"
    assert dict(result.dimensions)["umbod.cost.scope"] == "turn"


@pytest.mark.parametrize(
    "event,attributes,expected",
    [
        ("tool_result", {"tool_name": "Read"}, Disposition.UNMAPPED),
        (
            "codex.sse_event",
            {"event.kind": "response.completed"},
            Disposition.NON_ACTIVITY,
        ),
        (
            "codex.sse_event",
            {"event.kind": "response.completed", "input_token_count": "-1"},
            Disposition.FAILED,
        ),
        ("codex.turn_cost", {"usage.estimated_usd": "-5"}, Disposition.FAILED),
    ],
)
def test_only_unmapped_evidence_allows_fallback(
    event: str, attributes: dict[str, str], expected: Disposition
) -> None:
    assert producer_fact(_record(event, attributes)) == expected
