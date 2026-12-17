from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from umbod.core.telemetry.normalization.models import (
    IntegerEvidence,
    ReportedInteger,
    TokenUsage,
)


class Unavailable(Enum):
    UNAVAILABLE = "unavailable"


UNAVAILABLE = Unavailable.UNAVAILABLE
type TokenCount = int | Unavailable


@dataclass(frozen=True, slots=True)
class ModalityUsage:
    input_tokens: TokenCount
    output_tokens: TokenCount
    cache_read_input_tokens: TokenCount


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: TokenCount
    output_tokens: TokenCount
    cache_read_input_tokens: TokenCount
    cache_write_input_tokens: TokenCount
    reasoning_output_tokens: TokenCount
    text: ModalityUsage
    image: ModalityUsage
    audio: ModalityUsage
    cache_write_5m_input_tokens: TokenCount
    cache_write_1h_input_tokens: TokenCount
    reported_input_tokens: TokenCount
    reported_total_tokens: TokenCount

    @property
    def total_tokens(self) -> TokenCount:
        if isinstance(self.input_tokens, int) and isinstance(self.output_tokens, int):
            return _count(self.input_tokens + self.output_tokens)
        return UNAVAILABLE


def _count(value: object) -> TokenCount:
    if type(value) is int and 0 <= value <= 2**63 - 1:
        return value
    return UNAVAILABLE


def standard_usage(attributes: Mapping[str, object]) -> Usage:
    def count(key: str) -> TokenCount:
        return _count(attributes.get(f"gen_ai.usage.{key}"))

    def modality(name: str) -> ModalityUsage:
        return ModalityUsage(
            input_tokens=count(f"{name}.input_tokens"),
            output_tokens=count(f"{name}.output_tokens"),
            cache_read_input_tokens=count(f"{name}.cache_read.input_tokens"),
        )

    input_tokens = count("input_tokens")
    return Usage(
        input_tokens=input_tokens,
        output_tokens=count("output_tokens"),
        cache_read_input_tokens=count("cache_read.input_tokens"),
        cache_write_input_tokens=count("cache_write.input_tokens"),
        reasoning_output_tokens=count("reasoning.output_tokens"),
        text=modality("text"),
        image=modality("image"),
        audio=modality("audio"),
        cache_write_5m_input_tokens=UNAVAILABLE,
        cache_write_1h_input_tokens=UNAVAILABLE,
        reported_input_tokens=input_tokens,
        reported_total_tokens=UNAVAILABLE,
    )


def _reported(evidence: IntegerEvidence) -> TokenCount:
    return (
        _count(evidence.value) if isinstance(evidence, ReportedInteger) else UNAVAILABLE
    )


def producer_usage(usage: TokenUsage) -> Usage:
    unknown = ModalityUsage(UNAVAILABLE, UNAVAILABLE, UNAVAILABLE)
    return Usage(
        input_tokens=_reported(usage.inclusive_input)
        if usage.input_accounting != "not_reported"
        else UNAVAILABLE,
        output_tokens=_reported(usage.output),
        cache_read_input_tokens=_reported(usage.cache_read),
        cache_write_input_tokens=_reported(usage.cache_creation),
        reasoning_output_tokens=_reported(usage.reasoning),
        text=unknown,
        image=unknown,
        audio=unknown,
        cache_write_5m_input_tokens=_reported(usage.cache_creation_5m),
        cache_write_1h_input_tokens=_reported(usage.cache_creation_1h),
        reported_input_tokens=_reported(usage.input),
        reported_total_tokens=_reported(usage.reported_total),
    )
