from dataclasses import replace

import pytest

from umbod.core.telemetry.genai.metrics import (
    Interval,
    Measure,
    MetricPoint,
    MetricUsage,
    account_metrics,
    map_metric,
)
from umbod.core.telemetry.genai.models import Disposition, Evidence, Harness
from umbod.core.telemetry.genai.usage import UNAVAILABLE


_EVIDENCE = Evidence(
    "owner", "instance", Harness("family", "Family", "", ""), "receipt", 0, 100, "", ""
)
_NAME = "gen_ai.client.inference.usage.input_tokens"
_HISTOGRAM = "gen_ai.client.inference.operation.input_tokens"


def _point(
    start: int,
    end: int,
    value: object,
    *,
    mode: int = 1,
    evidence: Evidence = _EVIDENCE,
    name: str = _NAME,
    resource: str = "resource",
    scope: str = "scope",
    model: str = "model",
) -> MetricPoint:
    histogram = ".operation." in name
    data = {"aggregationTemporality": mode, "isMonotonic": True}
    mapped = map_metric(
        replace(evidence, position=end),
        {"name": name, "unit": "{token}", "histogram" if histogram else "sum": data},
        {
            "startTimeUnixNano": str(start),
            "timeUnixNano": str(end),
            "sum" if histogram else "asInt": value,
        },
        resource_id=resource,
        scope_id=scope,
        attributes={"gen_ai.request.model": model, "gen_ai.token.modality": "text"},
    )
    assert isinstance(mapped, MetricPoint)
    return mapped


def _usage(*points: MetricPoint) -> MetricUsage:
    (usage,) = account_metrics(points, Interval(10, 40), preferred={})
    return usage


def test_late_cumulative_retry_with_unknown_start_counts_only_increases() -> None:
    first = _point(0, 15, "10", mode=2)
    middle = _point(0, 20, 15, mode=2)
    last = _point(0, 40, 19, mode=2)
    retry = replace(middle, evidence=replace(middle.evidence, receipt_id="retry"))
    result = _usage(last, middle, first, retry, middle)
    assert result.tokens == 9
    assert result.partial
    assert [item.tokens for item in result.contributions] == [5, 4]
    assert set(result.contributions[0].evidence) == {
        first.evidence,
        middle.evidence,
        retry.evidence,
    }
    assert result == _usage(first, middle, retry, last)


def test_unknown_instance_cannot_establish_cross_receipt_baseline() -> None:
    unknown = replace(_EVIDENCE, instance="")
    first = _point(0, 20, 10, mode=2, evidence=unknown)
    second = _point(0, 40, 15, mode=2, evidence=replace(unknown, receipt_id="other"))
    result = _usage(first, second)
    assert result.tokens is UNAVAILABLE
    assert result.partial


def test_unknown_instance_overlapping_exports_are_not_confirmed_retries() -> None:
    unknown = replace(_EVIDENCE, instance="")
    first = _point(10, 40, 10, evidence=unknown)
    second = _point(10, 40, 10, evidence=replace(unknown, receipt_id="other"))
    result = _usage(first, second)
    assert result.tokens is UNAVAILABLE
    assert result.partial


def test_complete_epoch_reset_restarts_from_zero() -> None:
    result = _usage(
        _point(10, 20, 11, mode=2), _point(20, 30, 2, mode=2), _point(20, 40, 4, mode=2)
    )
    assert result.tokens == 15
    assert not result.partial


def test_unexplained_decrease_excludes_negative_interval() -> None:
    result = _usage(
        *(_point(10, end, value, mode=2) for end, value in [(20, 10), (30, 4), (40, 6)])
    )
    assert result.tokens == 12
    assert result.partial


def test_spanning_interval_is_not_prorated_but_supplies_baseline() -> None:
    result = _usage(
        _point(5, 20, 10, mode=2), _point(5, 30, 14, mode=2), _point(5, 50, 20, mode=2)
    )
    assert result.tokens == 4
    assert result.partial


def test_adjacent_deltas_and_identified_retry_are_counted_once() -> None:
    first = _point(10, 20, 5)
    result = _usage(first, _point(20, 40, 7), first)
    assert result.tokens == 12
    assert not result.partial


@pytest.mark.parametrize("start", [10, 15])
def test_conflicting_or_overlapping_deltas_are_excluded(start: int) -> None:
    result = _usage(_point(10, 20, 4), _point(start, 20, 7), _point(20, 40, 3))
    assert result.tokens == 3
    assert result.partial


def test_gap_preserves_known_zero() -> None:
    result = _usage(_point(10, 20, 0), _point(30, 40, 0))
    assert result.tokens == 0
    assert result.partial


@pytest.mark.parametrize("value", [None, -1, True, 1.5, "-4", 2**63])
def test_missing_or_invalid_counter_is_not_zero(value: object) -> None:
    result = _usage(_point(10, 40, value))
    assert result.tokens is UNAVAILABLE
    assert result.partial


def test_stream_partition_prevents_cross_owner_and_dimension_differences() -> None:
    points = [
        _point(10, 20, 10, mode=2),
        _point(10, 20, 11, mode=2, evidence=replace(_EVIDENCE, owner="other")),
        _point(10, 20, 12, mode=2, evidence=replace(_EVIDENCE, instance="other")),
        _point(10, 20, 13, mode=2, scope="other"),
        _point(10, 20, 14, mode=2, resource="other"),
        _point(10, 20, 15, mode=2, model="other"),
        _point(
            10,
            20,
            16,
            mode=2,
            name="gen_ai.client.inference.usage.cache_read.input_tokens",
        ),
    ]
    results = account_metrics(points, Interval(10, 20), preferred={})
    assert {result.tokens for result in results} == set(range(10, 17))
    assert {result.stream.measure for result in results} == {
        Measure.INPUT,
        Measure.CACHE_READ,
    }


def test_request_overlap_excludes_only_affected_interval() -> None:
    first = _point(10, 20, 30)
    second = _point(20, 40, 4)
    (result,) = account_metrics(
        [first, second],
        Interval(10, 40),
        preferred={first.stream.id: [Interval(12, 14)]},
    )
    assert result.tokens == 4
    assert result.partial


def test_no_recorded_value_flag_overrides_numeric_zero() -> None:
    mapped = map_metric(
        _EVIDENCE,
        {
            "name": _NAME,
            "unit": "{token}",
            "sum": {"isMonotonic": True, "aggregationTemporality": 1},
        },
        {"startTimeUnixNano": 10, "timeUnixNano": 40, "flags": 1, "asInt": "0"},
        resource_id="resource",
        scope_id="scope",
        attributes={},
    )
    assert isinstance(mapped, MetricPoint)
    assert _usage(mapped).tokens is UNAVAILABLE


def test_histogram_uses_sum_not_count() -> None:
    mapped = map_metric(
        _EVIDENCE,
        {
            "name": _HISTOGRAM,
            "unit": "{token}",
            "histogram": {"aggregationTemporality": 1},
        },
        {"startTimeUnixNano": 10, "timeUnixNano": 40, "count": "3", "sum": 42.0},
        resource_id="resource",
        scope_id="scope",
        attributes={},
    )
    assert isinstance(mapped, MetricPoint)
    assert _usage(mapped).tokens == 42


def test_histogram_missing_sum_does_not_infer_usage() -> None:
    assert _usage(_point(10, 40, None, name=_HISTOGRAM)).tokens is UNAVAILABLE


def test_histogram_is_not_added_to_overlapping_counter() -> None:
    counter = _point(10, 20, 13)
    histogram = _point(10, 40, 45, name=_HISTOGRAM)
    results = account_metrics([counter, histogram], Interval(10, 40), preferred={})
    assert {result.stream.instrument: result.tokens for result in results} == {
        _NAME: 13,
        _HISTOGRAM: UNAVAILABLE,
    }
    assert any(result.partial for result in results)


@pytest.mark.parametrize(
    "name,unit,monotonic",
    [
        ("gen_ai.client.token.usage", "{token}", True),
        (_NAME, "s", True),
        (_NAME, "{token}", False),
    ],
)
def test_unrecognized_or_incompatible_metric_declines_mapping(
    name: str, unit: str, monotonic: bool
) -> None:
    result = map_metric(
        _EVIDENCE,
        {
            "name": name,
            "unit": unit,
            "sum": {"aggregationTemporality": 1, "isMonotonic": monotonic},
        },
        {"startTimeUnixNano": 10, "timeUnixNano": 20, "asInt": 1},
        resource_id="resource",
        scope_id="scope",
        attributes={},
    )
    assert result is Disposition.UNMAPPED
