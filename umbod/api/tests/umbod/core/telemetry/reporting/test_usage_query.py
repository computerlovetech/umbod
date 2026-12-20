from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from umbod.core.telemetry.genai import (
    UNAVAILABLE,
    Activity,
    Evidence,
    Fact,
    Harness,
    Kind,
    Outcome,
    Usage,
)
from umbod.core.telemetry.genai.metrics import (
    Measure,
    MetricPoint,
    MetricStream,
    Temporality,
)
from umbod.core.telemetry.genai.usage import standard_usage
from umbod.core.telemetry.reporting import (
    Coverage,
    Filters,
    OwnerScope,
    Samples,
    Selection,
    Window,
)
from umbod.core.telemetry.reporting.usage_query import usage_query

_START = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=1)
_SELECTION = Selection(
    owner=OwnerScope(owner_id="alice"),
    window=Window(start=_START, end=_START + timedelta(microseconds=1)),
    filters=Filters(),
)
_EVIDENCE = Evidence(
    "alice",
    "instance",
    Harness("fourth", "Fourth", "web", "1"),
    "receipt",
    0,
    1,
    "",
    "",
)
_LABELS = (("gen_ai.provider.name", "provider"), ("gen_ai.request.model", "model"))
_USAGE = standard_usage(
    {"gen_ai.usage.input_tokens": 4, "gen_ai.usage.output_tokens": 2}
)


def _activity(identifier: str, kind: Kind, usage: Usage) -> Activity:
    fact = Fact(kind, Outcome.SUCCESS, _LABELS, usage)
    return Activity(
        identifier, _EVIDENCE, 1000, "start", UNAVAILABLE, UNAVAILABLE, "v1", fact
    )


def _point(stream_id: str, value: int) -> MetricPoint:
    stream = MetricStream(
        stream_id, "gen_ai.client.inference.usage.input_tokens", Measure.INPUT, _LABELS
    )
    return MetricPoint(_EVIDENCE, stream, Temporality.DELTA, 1000, 2000, value, "v1")


def test_only_selected_requests_are_eligible_and_zero_is_observed() -> None:
    zero = standard_usage({"gen_ai.usage.input_tokens": 0})
    request = _activity("first", Kind.CHAT, zero)
    activities = [
        request,
        _activity("second", Kind.MODEL_REQUEST, standard_usage({})),
        _activity("tool", Kind.EXECUTE_TOOL, standard_usage({})),
        _activity("fetch", Kind.FETCH_RESPONSE, _USAGE),
        replace(request, id="end", event_ns=2000),
        replace(request, id="foreign", evidence=replace(_EVIDENCE, owner="bob")),
    ]
    result = usage_query(_SELECTION, iter(activities), ())
    assert result.input_tokens.samples == Samples(known=1, eligible=2)
    assert result.input_tokens.value == 0
    assert result.input_tokens.coverage is Coverage.PARTIAL
    assert result.total_tokens.value is UNAVAILABLE


@pytest.mark.parametrize("reason", ["ambiguous_identity", "ambiguous_alias"])
def test_ambiguous_usage_is_not_confirmed(reason: str) -> None:
    request = _activity("one", Kind.CHAT, _USAGE)
    fact = replace(request.fact, dimensions=(("umbod.diagnostic", reason),))
    ambiguous = replace(request, id="two", fact=fact)
    result = usage_query(_SELECTION, [request, ambiguous], ())
    assert result.total_tokens.value == 6
    assert result.total_tokens.coverage is Coverage.PARTIAL
    assert result.total_tokens.samples == Samples(known=1, eligible=1)


def test_request_wins_over_overlapping_summary_and_metric() -> None:
    request = _activity("one", Kind.CHAT, _USAGE)
    summary = _activity("two", Kind.USAGE, _USAGE)
    result = usage_query(_SELECTION, [summary, request], [_point("stream", 50)])
    assert result.input_tokens.value == 4
    assert result.total_tokens.value == 6
    assert result.total_tokens.coverage is Coverage.PARTIAL


def test_overlapping_producers_only_deduplicate_within_each_owner() -> None:
    scope = OwnerScope(owner_id="alice", all_owned=True)
    selection = _SELECTION.model_copy(update={"owner": scope})
    request = _activity("one", Kind.CHAT, _USAGE)
    summary = replace(
        _activity("one", Kind.USAGE, _USAGE),
        evidence=replace(_EVIDENCE, owner="bob"),
    )
    points = [
        replace(_point("stream", value), evidence=replace(_EVIDENCE, owner=owner))
        for owner, value in (("alice", 8), ("bob", 12), ("carol", 17), ("unowned", 9))
    ]
    report = usage_query(selection, (request, summary), points)
    assert report.input_tokens.value == 25
    assert report.output_tokens.value == 4


def test_metric_fills_missing_measure_without_manufacturing_request_total() -> None:
    usage = standard_usage({"gen_ai.usage.output_tokens": 2})
    request = _activity("one", Kind.CHAT, usage)
    result = usage_query(_SELECTION, [request], [_point("stream", 0)])
    assert result.input_tokens.value == 0
    assert result.output_tokens.value == 2
    assert result.total_tokens.value is UNAVAILABLE


def test_overlapping_streams_do_not_hide_adjacent_disjoint_intervals() -> None:
    first = replace(_point("a", 3), end_ns=1500)
    duplicate = replace(_point("b", 3), end_ns=1500)
    second = replace(_point("b", 5), start_ns=1500)
    result = usage_query(_SELECTION, (), [second, duplicate, first])
    assert result.input_tokens.value == 8
    assert result.input_tokens.coverage is Coverage.PARTIAL


def test_fetch_response_metrics_do_not_count_the_original_request_again() -> None:
    point = _point("fetch", 10)
    stream = replace(point.stream, dimensions=(("gen_ai.operation.name", "fetch_response"),))
    result = usage_query(_SELECTION, (), [replace(point, stream=stream)])
    assert result.input_tokens.value is UNAVAILABLE


def test_conflicting_streams_do_not_win_by_stream_id() -> None:
    for values in ((100, 4), (4, 100)):
        points = [_point("a", values[0]), _point("b", values[1])]
        assert usage_query(_SELECTION, (), points).input_tokens.value is UNAVAILABLE


def test_conflicting_summaries_do_not_win_by_activity_id() -> None:
    first = _activity("first", Kind.USAGE, _USAGE)
    second = _activity(
        "second", Kind.USAGE, standard_usage({"gen_ai.usage.input_tokens": 9})
    )
    report = usage_query(_SELECTION, (first, second), ())
    assert report.input_tokens.value is UNAVAILABLE


def test_disjoint_producer_scopes_add_only_confirmed_measures() -> None:
    request = _activity("one", Kind.CHAT, _USAGE)
    summary = replace(
        _activity("two", Kind.USAGE, _USAGE),
        evidence=replace(_EVIDENCE, instance="second"),
    )
    point = replace(_point("third", 10), evidence=replace(_EVIDENCE, instance="third"))
    result = usage_query(_SELECTION, [request, summary], [point])
    assert result.input_tokens.value == 18
    assert result.input_tokens.samples is UNAVAILABLE
    assert result.total_tokens.value == 12
    assert result.total_tokens.coverage is Coverage.PARTIAL


def test_cumulative_baseline_before_window_is_used_without_prorating() -> None:
    point = replace(_point("one", 20), start_ns=1, temporality=Temporality.CUMULATIVE)
    baseline = replace(point, end_ns=1000, value=13)
    foreign = replace(point, evidence=replace(_EVIDENCE, owner="bob"), value=50)
    crossing = replace(_point("two", 100), end_ns=2001)
    result = usage_query(_SELECTION, (), iter([point, baseline, foreign, crossing]))
    assert result.input_tokens.value == 7
    assert result.input_tokens.coverage is Coverage.PARTIAL
    assert result.total_tokens.value is UNAVAILABLE


@pytest.mark.parametrize(
    "filters",
    [
        Filters(provider="provider", model="other"),
        Filters(harness="fourth", variant="desktop"),
        Filters(agent="worker"),
        Filters(conversation_id="conversation"),
        Filters(tool="read"),
    ],
)
def test_no_fallback_to_unfiltered_usage(filters: Filters) -> None:
    selection = _SELECTION.model_copy(update={"filters": filters})
    result = usage_query(
        selection, [_activity("one", Kind.CHAT, _USAGE)], [_point("a", 9)]
    )
    assert result.input_tokens.value is UNAVAILABLE
