from typing import Annotated, Literal

from pydantic import Field

from umbod.core.telemetry.genai import Kind, Outcome
from umbod.core.telemetry.reporting import (
    Coverage,
    Dimension,
    Samples,
    Tokens,
    UsageResult,
)
from umbod.core.telemetry.reporting.selection import Identifier, Instant, ReportingModel


class Harness(ReportingModel):
    id: Identifier
    display_name: Identifier
    variants: tuple[Identifier, ...]
    version: Identifier | None
    icon_key: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] | None
    supported_dimensions: tuple[Dimension, ...] | None


class Measure(ReportingModel):
    value: int | float | None
    unit: Literal["ms", "tokens"]
    coverage: Coverage
    samples: Samples | None

    @classmethod
    def tokens(cls, tokens: Tokens) -> "Measure":
        return cls(
            value=tokens.value if isinstance(tokens.value, int) else None,
            unit="tokens",
            coverage=tokens.coverage,
            samples=tokens.samples if isinstance(tokens.samples, Samples) else None,
        )


class Usage(ReportingModel):
    input_tokens: Measure
    output_tokens: Measure
    total_tokens: Measure
    cache_read_input_tokens: Measure
    cache_write_input_tokens: Measure
    reasoning_output_tokens: Measure
    costs: None

    @property
    def observed(self) -> bool:
        return any(
            measure.value is not None
            for measure in (
                self.input_tokens,
                self.output_tokens,
                self.total_tokens,
                self.cache_read_input_tokens,
                self.cache_write_input_tokens,
                self.reasoning_output_tokens,
            )
        )

    @classmethod
    def from_result(cls, result: UsageResult) -> "Usage":
        return cls(
            input_tokens=Measure.tokens(result.input_tokens),
            output_tokens=Measure.tokens(result.output_tokens),
            total_tokens=Measure.tokens(result.total_tokens),
            cache_read_input_tokens=Measure.tokens(result.cache_read_input_tokens),
            cache_write_input_tokens=Measure.tokens(result.cache_write_input_tokens),
            reasoning_output_tokens=Measure.tokens(result.reasoning_output_tokens),
            costs=None,
        )


class Outcomes(ReportingModel):
    success: int
    error: int
    blocked: int
    cancelled: int
    timed_out: int
    unknown: int

    @property
    def failure_rate(self) -> float | None:
        failures = self.error + self.timed_out
        executions = failures + self.success
        return failures / executions if executions else None


class Totals(ReportingModel):
    operations: int
    conversations: int
    agent_invocations: int
    tool_executions: int
    skill_activations: int
    permissions: int
    outcomes: Outcomes
    failure_rate: float | None
    duration_ms: Measure
    usage: Usage


class Group(ReportingModel):
    key: str
    label: str
    filters: dict[str, str]
    totals: Totals


class Operation(ReportingModel):
    id: Identifier
    harness: Harness
    kind: Kind
    event_time: Instant
    time_basis: Literal["start", "event", "observed", "receipt"]
    outcome: Outcome
    variant: Identifier | None
    conversation_id: Identifier | None
    agent: Identifier | None
    provider: Identifier | None
    model: Identifier | None
    response_model: Identifier | None
    tool: Identifier | None
    duration_ms: float | None
    parent_id: Identifier | None


class Conversation(ReportingModel):
    id: Identifier
    display_reference: Identifier
    harness: Harness
    variant: Identifier | None
    first_seen_at: Instant
    last_seen_at: Instant
    totals: Totals
