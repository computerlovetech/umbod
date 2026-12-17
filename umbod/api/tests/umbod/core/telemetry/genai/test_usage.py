import pytest

from umbod.core.telemetry.genai.usage import (
    UNAVAILABLE,
    ModalityUsage,
    producer_usage,
    standard_usage,
)
from umbod.core.telemetry.normalization.models import (
    InvalidValue,
    MissingValue,
    ReportedInteger,
    TokenUsage,
)


def test_standard_usage_keeps_overlapping_breakdowns_out_of_total() -> None:
    usage = standard_usage(
        {
            "gen_ai.usage.input_tokens": 100,
            "gen_ai.usage.output_tokens": 20,
            "gen_ai.usage.cache_read.input_tokens": 40,
            "gen_ai.usage.cache_write.input_tokens": 10,
            "gen_ai.usage.reasoning.output_tokens": 5,
            "gen_ai.usage.text.input_tokens": 60,
            "gen_ai.usage.text.output_tokens": 12,
            "gen_ai.usage.text.cache_read.input_tokens": 30,
            "gen_ai.usage.image.input_tokens": 25,
            "gen_ai.usage.image.output_tokens": 2,
            "gen_ai.usage.image.cache_read.input_tokens": 7,
            "gen_ai.usage.audio.input_tokens": 15,
            "gen_ai.usage.audio.output_tokens": 1,
            "gen_ai.usage.audio.cache_read.input_tokens": 3,
        }
    )

    assert usage.total_tokens == 120
    assert usage.cache_read_input_tokens == 40
    assert usage.cache_write_input_tokens == 10
    assert usage.reasoning_output_tokens == 5
    assert usage.text == ModalityUsage(60, 12, 30)
    assert usage.image == ModalityUsage(25, 2, 7)
    assert usage.audio == ModalityUsage(15, 1, 3)


@pytest.mark.parametrize("invalid", [True, False, -1, 2**63, 1.0, "4", [], {}, None])
def test_invalid_counts_leave_other_evidence_intact(invalid: object) -> None:
    usage = standard_usage(
        {
            "gen_ai.usage.input_tokens": invalid,
            "gen_ai.usage.output_tokens": 0,
            "gen_ai.usage.cache_read.input_tokens": 4,
            "gen_ai.usage.reasoning.output_tokens": invalid,
        }
    )

    assert usage.input_tokens is UNAVAILABLE
    assert usage.output_tokens == 0
    assert usage.cache_read_input_tokens == 4
    assert usage.reasoning_output_tokens is UNAVAILABLE
    assert usage.total_tokens is UNAVAILABLE


def test_breakdowns_do_not_replace_missing_totals() -> None:
    usage = standard_usage(
        {"gen_ai.usage.reasoning.output_tokens": 5, "gen_ai.usage.input_tokens": 0}
    )

    assert usage.output_tokens is UNAVAILABLE
    assert usage.total_tokens is UNAVAILABLE


def test_zero_total_is_known_without_breakdowns() -> None:
    usage = standard_usage(
        {"gen_ai.usage.input_tokens": 0, "gen_ai.usage.output_tokens": 0}
    )

    assert usage.total_tokens == 0
    assert usage.cache_read_input_tokens is UNAVAILABLE


def test_sum_outside_integer_range_is_unavailable() -> None:
    usage = standard_usage(
        {"gen_ai.usage.input_tokens": 2**63 - 1, "gen_ai.usage.output_tokens": 1}
    )

    assert usage.input_tokens == 2**63 - 1
    assert usage.total_tokens is UNAVAILABLE


def _integer(value: int) -> ReportedInteger:
    return ReportedInteger(kind="integer", value=value, representation="integer")


def _exclusive_usage() -> TokenUsage:
    return TokenUsage(
        input=_integer(50),
        output=_integer(20),
        cache_read=_integer(40),
        cache_creation=_integer(10),
        cache_creation_5m=_integer(7),
        cache_creation_1h=_integer(3),
        reasoning=MissingValue(kind="missing"),
        reported_total=MissingValue(kind="missing"),
        inclusive_input=_integer(100),
        derived_total=_integer(120),
        input_accounting="excludes_cache",
        reasoning_accounting="not_reported",
        zero_authority="producer_report_only",
    )


def test_exclusive_input_uses_normalized_cache_inclusive_count_once() -> None:
    usage = producer_usage(_exclusive_usage())

    assert usage.reported_input_tokens == 50
    assert usage.input_tokens == 100
    assert usage.cache_read_input_tokens == 40
    assert usage.cache_write_input_tokens == 10
    assert usage.cache_write_5m_input_tokens == 7
    assert usage.cache_write_1h_input_tokens == 3
    assert usage.reasoning_output_tokens is UNAVAILABLE
    assert usage.total_tokens == 120


def test_inclusive_input_and_reasoning_are_not_added_again() -> None:
    evidence = _exclusive_usage().model_copy(
        update={
            "input": _integer(100),
            "input_accounting": "includes_cache",
            "reasoning": _integer(5),
            "reasoning_accounting": "included_in_output",
            "reported_total": _integer(130),
        }
    )

    usage = producer_usage(evidence)

    assert usage.reasoning_output_tokens == 5
    assert usage.reported_total_tokens == 130
    assert usage.total_tokens == 120


def test_unknown_input_accounting_preserves_only_the_reported_input() -> None:
    evidence = _exclusive_usage().model_copy(
        update={"input_accounting": "not_reported"}
    )

    usage = producer_usage(evidence)

    assert usage.reported_input_tokens == 50
    assert usage.input_tokens is UNAVAILABLE
    assert usage.total_tokens is UNAVAILABLE


def test_incomplete_cache_composition_stays_partial_even_with_reported_total() -> None:
    invalid = InvalidValue(kind="invalid", reason="wrong_type")
    evidence = _exclusive_usage().model_copy(
        update={
            "cache_creation": invalid,
            "inclusive_input": invalid,
            "derived_total": invalid,
            "reported_total": _integer(120),
        }
    )

    usage = producer_usage(evidence)

    assert usage.reported_input_tokens == 50
    assert usage.cache_write_input_tokens is UNAVAILABLE
    assert usage.input_tokens is UNAVAILABLE
    assert usage.output_tokens == 20
    assert usage.total_tokens is UNAVAILABLE
