from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from umbod.core.telemetry.genai import UNAVAILABLE, Usage
from umbod.core.telemetry.genai.usage import TokenCount, Unavailable

from .selection import ReportingModel


class Coverage(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


type Count = Annotated[int, Field(ge=0)]


class Samples(ReportingModel):
    known: Count
    eligible: Count

    @model_validator(mode="after")
    def validate_counts(self) -> Self:
        if self.known > self.eligible:
            raise ValueError("Known samples exceed eligible samples")
        return self


class Tokens(ReportingModel):
    value: Count | Unavailable
    unit: Literal["tokens"]
    coverage: Coverage
    samples: Samples | Unavailable

    @model_validator(mode="after")
    def validate_coverage(self) -> Self:
        if (self.value is UNAVAILABLE) != (self.coverage is Coverage.UNAVAILABLE):
            raise ValueError("Value must agree with coverage")
        if isinstance(self.samples, Samples):
            if (
                self.coverage is Coverage.COMPLETE
                and self.samples.known != self.samples.eligible
            ):
                raise ValueError("Complete coverage requires all samples")
            if self.coverage is Coverage.UNAVAILABLE and self.samples.known:
                raise ValueError("Unavailable measure cannot have known samples")
        return self


class UsageResult(ReportingModel):
    input_tokens: Tokens
    output_tokens: Tokens
    total_tokens: Tokens
    cache_read_input_tokens: Tokens
    cache_write_input_tokens: Tokens
    reasoning_output_tokens: Tokens


def summarize_usage(
    disjoint_requests: Iterable[Usage],
    *,
    uncertain_overlap: bool,
) -> UsageResult:
    requests = tuple(disjoint_requests)

    def tokens(read: Callable[[Usage], TokenCount]) -> Tokens:
        values = [value for usage in requests if isinstance(value := read(usage), int)]
        samples = Samples(known=len(values), eligible=len(requests))
        coverage = Coverage.UNAVAILABLE
        if values:
            complete = samples.known == samples.eligible and not uncertain_overlap
            coverage = Coverage.COMPLETE if complete else Coverage.PARTIAL
        return Tokens(
            value=sum(values) if values else UNAVAILABLE,
            unit="tokens",
            coverage=coverage,
            samples=samples,
        )

    return UsageResult(
        input_tokens=tokens(lambda usage: usage.input_tokens),
        output_tokens=tokens(lambda usage: usage.output_tokens),
        total_tokens=tokens(lambda usage: usage.total_tokens),
        cache_read_input_tokens=tokens(lambda usage: usage.cache_read_input_tokens),
        cache_write_input_tokens=tokens(lambda usage: usage.cache_write_input_tokens),
        reasoning_output_tokens=tokens(lambda usage: usage.reasoning_output_tokens),
    )
