from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Protocol

from pydantic import ConfigDict, Field, StrictInt, field_validator

from umbod.proxies import Model


class ClosedModel(Model):
    model_config = ConfigDict(extra="forbid")


class EventParams(ClosedModel):
    meta: dict[str, object] = Field(alias="_meta")


class ListParams(EventParams):
    cursor: None = None


class PollParams(EventParams):
    name: str
    arguments: dict[str, object]
    cursor: str | None = None
    max_events: Annotated[StrictInt, Field(gt=0)] | None = Field(default=None, alias="maxEvents")
    max_age_ms: Annotated[StrictInt, Field(ge=0)] | None = Field(default=None, alias="maxAgeMs")

    @field_validator("max_events", "max_age_ms", mode="before")
    @classmethod
    def require_integer(cls, value: object) -> object:
        if value is None:
            raise ValueError("Expected an integer")
        return value


@dataclass(frozen=True)
class Descriptor:
    name: str
    description: str
    arguments: type[ClosedModel]
    payload: type[ClosedModel]

    def render(self) -> dict[str, object]:
        return {
            "name": self.name,
            "description": self.description,
            "delivery": ["poll"],
            "inputSchema": self.arguments.model_json_schema(),
            "payloadSchema": self.payload.model_json_schema(),
        }


def occurrence(event_id: str, name: str, timestamp: datetime, data: ClosedModel) -> dict[str, object]:
    return {
        "eventId": event_id,
        "name": name,
        "timestamp": timestamp.astimezone(UTC).isoformat(),
        "data": data.model_dump(mode="json"),
    }


class PageInfo(Protocol):
    @property
    def cursor(self) -> str: ...

    @property
    def truncated(self) -> bool: ...

    @property
    def has_more(self) -> bool: ...


def poll_result(page: PageInfo, events: list[dict[str, object]]) -> dict[str, object]:
    return {
        "resultType": "complete",
        "events": events,
        "cursor": page.cursor,
        "truncated": page.truncated,
        "hasMore": page.has_more,
        "nextPollMs": 5000,
    }
