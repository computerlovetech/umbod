import pytest

from umbod.core.telemetry.genai import UNAVAILABLE
from umbod.core.telemetry.genai.usage import standard_usage
from umbod.core.telemetry.reporting import (
    Coverage,
    Samples,
    Tokens,
    summarize_usage,
)


def test_measured_zero_and_missing_usage_return_partial_zero() -> None:
    zero = standard_usage(
        {"gen_ai.usage.input_tokens": 0, "gen_ai.usage.output_tokens": 0}
    )
    result = summarize_usage(
        [zero, standard_usage({})], uncertain_overlap=False
    )
    assert result.total_tokens == Tokens(
        value=0,
        unit="tokens",
        coverage=Coverage.PARTIAL,
        samples=Samples(known=1, eligible=2),
    )
    assert result.cache_read_input_tokens.value is UNAVAILABLE
    assert result.cache_read_input_tokens.coverage is Coverage.UNAVAILABLE


@pytest.mark.parametrize(
    "uncertain, coverage", [(False, Coverage.COMPLETE), (True, Coverage.PARTIAL)]
)
def test_included_breakdowns_do_not_inflate_usage(
    uncertain: bool, coverage: Coverage
) -> None:
    usage = standard_usage(
        {
            "gen_ai.usage.input_tokens": 100,
            "gen_ai.usage.output_tokens": 20,
            "gen_ai.usage.cache_read.input_tokens": 40,
            "gen_ai.usage.reasoning.output_tokens": 5,
        }
    )
    result = summarize_usage([usage], uncertain_overlap=uncertain)
    assert result.total_tokens.value == 120
    assert result.total_tokens.coverage is coverage
    assert result.cache_read_input_tokens.value == 40
    assert result.reasoning_output_tokens.value == 5


def test_empty_selection_has_no_observed_tokens() -> None:
    result = summarize_usage([], uncertain_overlap=False)
    assert result.total_tokens.value is UNAVAILABLE
    assert result.total_tokens.samples == Samples(known=0, eligible=0)


def test_invalid_coverage_rejects_missing_observations() -> None:
    with pytest.raises(ValueError, match="exceed eligible"):
        Samples(known=2, eligible=1)
    with pytest.raises(ValueError, match="requires all samples"):
        Tokens(
            value=0,
            unit="tokens",
            coverage=Coverage.COMPLETE,
            samples=Samples(known=1, eligible=2),
        )
