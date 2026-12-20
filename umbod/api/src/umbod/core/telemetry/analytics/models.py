from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    ConfigDict,
    Field,
    StrictStr,
    model_validator,
)

from umbod.proxies import Model


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Value must not be blank")
    return value


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_utc)]
NonblankString = Annotated[StrictStr, AfterValidator(_nonblank)]


class AnalyticsModel(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LogDimension(str, Enum):
    SOURCE = "source"
    EVENT_NAME = "event_name"
    SEVERITY = "severity"
    SESSION_ID = "session_id"
    TOOL_NAME = "tool_name"
    ACTIVITY_KIND = "activity_kind"
    OUTCOME = "outcome"


class TimeRange(AnalyticsModel):
    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def ordered_range(self) -> Self:
        if self.start >= self.end:
            raise ValueError("Start must precede end")
        return self


class MissingDimensionValue(AnalyticsModel):
    kind: Literal["missing"]


class PresentDimensionValue(AnalyticsModel):
    kind: Literal["present"]
    value: StrictStr


class DimensionGroup(AnalyticsModel):
    dimension: LogDimension
    value: Annotated[
        MissingDimensionValue | PresentDimensionValue, Field(discriminator="kind")
    ]
