from datetime import UTC, datetime, timedelta
from enum import Enum, StrEnum
from typing import Annotated, Self

from pydantic import AfterValidator, AwareDatetime, ConfigDict, model_validator

from umbod.core.telemetry.genai import Activity, Kind, Outcome
from umbod.proxies import Model


class ReportingModel(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


def _nonblank(value: str) -> str:
    if not value.strip() or not value.isprintable():
        raise ValueError("Expected a nonblank printable value")
    return value


type Identifier = Annotated[str, AfterValidator(_nonblank)]
type Instant = Annotated[AwareDatetime, AfterValidator(_utc)]


class OwnerScope(ReportingModel):
    owner_id: Identifier
    all_owned: bool = False

    def includes(self, owner_id: str) -> bool:
        if self.all_owned:
            return bool(owner_id.strip()) and owner_id != "unowned" and owner_id.isprintable()
        return self.owner_id == owner_id

    @model_validator(mode="after")
    def require_reader(self) -> Self:
        if self.owner_id == "unowned":
            raise ValueError("Shared collector evidence has no personal scope")
        return self


class Window(ReportingModel):
    start: Instant
    end: Instant

    @model_validator(mode="after")
    def validate_span(self) -> Self:
        if not timedelta() < self.end - self.start <= timedelta(days=90):
            raise ValueError("Expected a positive window of at most 90 days")
        return self

    def contains(self, event_ns: int) -> bool:
        instant = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
            microseconds=event_ns // 1000
        )
        return self.start <= instant < self.end


class Dimension(StrEnum):
    HARNESS = "harness"
    VARIANT = "variant"
    AGENT = "agent"
    PROVIDER = "provider"
    MODEL = "model"
    TOOL = "tool"
    OUTCOME = "outcome"
    OPERATION = "operation"
    DAY = "day"


class Unrestricted(Enum):
    ANY = 0


class UnknownProvider(Enum):
    UNKNOWN = 1


ANY = Unrestricted.ANY
UNKNOWN_PROVIDER = UnknownProvider.UNKNOWN
type Exact = Identifier | Unrestricted


class Filters(ReportingModel):
    harness: Exact = ANY
    variant: Exact = ANY
    conversation_id: Exact = ANY
    agent: Exact = ANY
    provider: Exact | UnknownProvider = ANY
    model: Exact = ANY
    operation: Kind | Unrestricted = ANY
    outcome: Outcome | Unrestricted = ANY
    tool: Exact = ANY

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if self.variant is not ANY and self.harness is ANY:
            raise ValueError("Variant requires harness")
        if self.model is not ANY and self.provider is ANY:
            raise ValueError("Requested model requires provider scope")
        return self

    def matches(self, activity: Activity) -> bool:
        harness = activity.evidence.harness
        fact = activity.fact
        dimensions = dict(fact.dimensions)
        provider = dimensions.get("gen_ai.provider.name", UNKNOWN_PROVIDER)
        if provider is UNKNOWN_PROVIDER and "gen_ai.request.model" not in dimensions:
            provider = ""
        comparisons = (
            (self.harness, harness.family),
            (self.variant, harness.variant),
            (self.conversation_id, activity.conversation_id),
            (self.agent, dimensions.get("gen_ai.agent.id", "")),
            (self.provider, provider),
            (self.model, dimensions.get("gen_ai.request.model", "")),
            (self.operation, fact.kind),
            (self.outcome, fact.outcome),
            (self.tool, dimensions.get("gen_ai.tool.name", "")),
        )
        return all(
            expected is ANY or expected == actual for expected, actual in comparisons
        )


class Selection(ReportingModel):
    owner: OwnerScope
    window: Window
    filters: Filters

    def matches(self, activity: Activity) -> bool:
        return (
            self.owner.includes(activity.evidence.owner)
            and self.window.contains(activity.event_ns)
            and self.filters.matches(activity)
        )
