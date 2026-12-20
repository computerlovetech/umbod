from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from umbod.core.activity.reports import (
    conversations,
    groups,
    harnesses,
    operation,
    totals,
    usage,
)
from umbod.core.telemetry.genai import (
    UNAVAILABLE,
    Activity,
    Evidence,
    Fact,
    Harness,
    Kind,
    Outcome,
)
from umbod.core.telemetry.genai.metrics import (
    Measure,
    MetricPoint,
    MetricStream,
    Temporality,
)
from umbod.core.telemetry.genai.usage import standard_usage
from umbod.core.telemetry.reporting import (
    UNKNOWN_PROVIDER,
    Coverage,
    Dimension,
    Filters,
    OwnerScope,
    Samples,
    Selection,
    Window,
)

_START = datetime(2026, 1, 1, tzinfo=UTC)
_NS = int(_START.timestamp()) * 1_000_000_000
_DAY = 86_400_000_000_000
_SELECTION = Selection(
    owner=OwnerScope(owner_id="alice"),
    window=Window(start=_START, end=_START + timedelta(days=2)),
    filters=Filters(),
)
_EVIDENCE = Evidence(
    "alice",
    "private-instance",
    Harness("fourth", "Fourth", "cli", "1"),
    "secret-receipt",
    0,
    _NS,
    "",
    "",
)
_SESSION = ("gen_ai.conversation.id", "private-session")
_MODEL = ("gen_ai.request.model", "requested")
_TOOL = ("gen_ai.tool.name", "load_skill")
_AGENT = ("gen_ai.agent.id", "agent")


def _activity(
    key: str, kind: Kind, *labels: tuple[str, str], outcome: Outcome = Outcome.SUCCESS
) -> Activity:
    return Activity(
        key,
        _EVIDENCE,
        _NS,
        "start",
        UNAVAILABLE,
        UNAVAILABLE,
        "adapter",
        Fact(kind, outcome, labels, standard_usage({})),
    )


def _metric() -> MetricPoint:
    stream = MetricStream(
        "stream", "gen_ai.client.inference.usage.input_tokens", Measure.INPUT, (_MODEL,)
    )
    return MetricPoint(
        _EVIDENCE, stream, Temporality.DELTA, _NS, _NS + _DAY, 12, "adapter"
    )


def test_detail_maps_only_safe_fields_and_scoped_relationships() -> None:
    item = _activity(
        "item",
        Kind.CHAT,
        _SESSION,
        _MODEL,
        _AGENT,
        ("gen_ai.provider.name", "provider"),
        ("gen_ai.response.model", "actual"),
        ("trace_id", "private-trace"),
        ("parent_span_id", "private-span"),
        ("gen_ai.response.id", "private-response"),
        ("exception.message", "private-error"),
    )
    detail = operation(replace(item, duration_ns=1_500_000))
    assert detail.parent_id == _EVIDENCE.scoped_id(
        "span", "private-trace", "private-span"
    )
    assert detail.conversation_id == item.conversation_id
    assert (detail.provider, detail.model, detail.response_model, detail.agent) == (
        "provider",
        "requested",
        "actual",
        "agent",
    )
    assert detail.duration_ms == 1.5
    serialized = detail.model_dump_json()
    assert "private" not in serialized
    assert "secret" not in serialized


def test_selection_counts_canonical_operations_and_separates_extensions() -> None:
    load = _activity(
        "load",
        Kind.EXECUTE_TOOL,
        _SESSION,
        _TOOL,
        ("umbod.tool.refinement", "load_skill"),
    )
    blocked = replace(
        load, id="blocked", fact=replace(load.fact, outcome=Outcome.BLOCKED)
    )
    items = (
        load,
        load,
        blocked,
        _activity("invoke", Kind.INVOKE_AGENT, _SESSION),
        _activity("permission", Kind.PERMISSION, _TOOL),
        _activity("activation", Kind.SKILL_ACTIVATION),
        replace(load, id="foreign", evidence=replace(_EVIDENCE, owner="bob")),
        replace(load, id="late", event_ns=_NS + 2 * _DAY),
    )
    result = totals(_SELECTION, items, ())
    assert result.operations == 3
    assert result.conversations == result.agent_invocations == 1
    assert result.tool_executions == result.skill_activations == 2
    assert result.permissions == 1
    assert result.outcomes.blocked == 1


def test_tool_drilldown_only_counts_executions() -> None:
    items = (
        _activity("tool", Kind.EXECUTE_TOOL, _TOOL),
        _activity("permission", Kind.PERMISSION, _TOOL),
    )
    (tool,) = groups(_SELECTION, items, (), Dimension.TOOL)
    assert tool.filters == {"operation": "execute_tool", "tool": "load_skill"}
    assert tool.totals.operations == 1
    assert tool.totals.permissions == 0


def test_execution_rate_and_mean_duration_exclude_unobserved_samples() -> None:
    items = tuple(
        _activity(outcome.value, Kind.EXECUTE_TOOL, outcome=outcome)
        for outcome in Outcome
    )
    observed = (
        replace(items[0], duration_ns=0),
        replace(items[1], duration_ns=3_000_000),
        *items[2:],
    )
    result = totals(_SELECTION, observed, ())
    assert result.failure_rate == pytest.approx(2 / 3)
    assert result.duration_ms.value == 1.5
    assert result.duration_ms.samples == Samples(known=2, eligible=6)
    assert result.duration_ms.coverage is Coverage.PARTIAL
    blocked = _activity("blocked", Kind.EXECUTE_TOOL, outcome=Outcome.BLOCKED)
    assert totals(_SELECTION, (blocked,), ()).failure_rate is None


def test_zero_is_known_and_missing_usage_is_not_an_observation() -> None:
    missing = _activity("missing", Kind.CHAT)
    zero = replace(
        missing,
        id="zero",
        fact=replace(
            missing.fact, usage=standard_usage({"gen_ai.usage.input_tokens": 0})
        ),
    )
    assert usage(zero).input_tokens.value == 0
    report = totals(_SELECTION, (zero, missing), ())
    assert report.usage.input_tokens.value == 0
    assert report.usage.input_tokens.samples == Samples(known=1, eligible=2)
    assert report.usage.input_tokens.coverage is Coverage.PARTIAL
    assert report.usage.total_tokens.value is None
    assert report.usage.costs is None
    assert report.duration_ms.coverage is Coverage.UNAVAILABLE


def test_provider_scopes_model_keys_and_unknown_filter_matches_only_requested_model() -> (
    None
):
    items = (
        _activity("unknown", Kind.CHAT, _MODEL),
        _activity("known", Kind.CHAT, _MODEL, ("gen_ai.provider.name", "acme")),
        _activity("tool", Kind.EXECUTE_TOOL, _TOOL),
    )
    result = groups(_SELECTION, items, (), Dimension.MODEL)
    assert len({group.key for group in result}) == 2
    assert {group.filters["provider"] for group in result} == {"acme", "__unknown__"}
    scope = Selection(
        owner=_SELECTION.owner,
        window=_SELECTION.window,
        filters=Filters(provider=UNKNOWN_PROVIDER, model="requested"),
    )
    assert totals(scope, items, ()).operations == 1
    assert groups(scope, items, (), Dimension.TOOL) == ()


def test_discovery_merges_variants_and_reports_unknown_capabilities_without_registry() -> (
    None
):
    item = _activity("item", Kind.CHAT)
    metric = replace(
        _metric(),
        evidence=replace(
            _EVIDENCE, harness=Harness("fourth", "Fourth", "desktop", "2")
        ),
    )
    (family,) = harnesses((item,), (metric,))
    assert family.variants == ("cli", "desktop")
    assert family.version is family.icon_key is family.supported_dimensions is None
    with pytest.raises(ValueError, match="icon_key"):
        type(family).model_validate({**family.model_dump(), "icon_key": "https://invalid"})
    assert harnesses((), (metric,))[0].id == "fourth"


def test_metric_only_usage_grouped_by_supported_dimensions_and_not_allocated_to_tools() -> (
    None
):
    metric = _metric()
    (model,) = groups(_SELECTION, (), (metric,), Dimension.MODEL)
    assert model.totals.operations == 0
    assert model.totals.usage.input_tokens.value == 12
    assert model.totals.usage.input_tokens.samples is None
    (first,) = groups(_SELECTION, (), (metric,), Dimension.DAY)
    assert first.key == "2026-01-01"
    assert first.totals.usage.input_tokens.value == 12
    (tool,) = groups(
        _SELECTION,
        (_activity("tool", Kind.EXECUTE_TOOL, _TOOL),),
        (metric,),
        Dimension.TOOL,
    )
    assert tool.totals.usage.input_tokens.value is None


def test_matching_conversation_excludes_ungrouped_and_nonmatching_operations() -> None:
    chat = _activity("chat", Kind.CHAT, _SESSION)
    items = (
        replace(chat, event_ns=_NS + _DAY),
        _activity("tool", Kind.EXECUTE_TOOL, _SESSION),
        _activity("other", Kind.CHAT),
    )
    scope = Selection(
        owner=_SELECTION.owner,
        window=_SELECTION.window,
        filters=Filters(operation=Kind.CHAT),
    )
    (conversation,) = conversations(scope, items)
    assert conversation.id == chat.conversation_id
    assert "private" not in conversation.model_dump_json()
    assert (
        conversation.first_seen_at
        == conversation.last_seen_at
        == _START + timedelta(days=1)
    )
    assert conversation.totals.operations == 1
    assert totals(scope, items, ()).operations == 2
