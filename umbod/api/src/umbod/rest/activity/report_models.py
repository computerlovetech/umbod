from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from umbod.core.activity.collection import CollectionWindow
from umbod.core.activity.reports import Conversation, Group, Harness, Operation, Totals, Usage
from umbod.core.telemetry.genai import Kind, Outcome
from umbod.core.telemetry.reporting import (
    UNKNOWN_PROVIDER, Dimension, Filters, Order, OwnerScope, Selection, Window,
)
from umbod.proxies import Model

from .models import Timestamp


type Exact = Annotated[str, Field(min_length=1, max_length=1024)]
type Continuation = Annotated[str, Field(min_length=1, max_length=16384)]


class DiscoveryQuery(Model):
    model_config = ConfigDict(extra="forbid")


class DetailQuery(DiscoveryQuery):
    snapshot: Continuation | None = None


class ReportQuery(DetailQuery):
    start: Timestamp = Field(alias="from")
    end: Timestamp = Field(alias="to")
    harness: Exact | None = None
    variant: Exact | None = None
    conversation_id: Exact | None = None
    agent: Exact | None = None
    provider: Exact | None = None
    model: Exact | None = None
    operation: Kind | None = None
    outcome: Outcome | None = None
    tool: Exact | None = None

    def selection(self, owner: OwnerScope) -> Selection:
        bounds = CollectionWindow.model_validate({"start": self.start, "end": self.end})
        window = Window(start=bounds.start, end=bounds.end)
        selected = self.model_dump(include=set(Filters.model_fields), exclude_none=True)
        if self.provider == "__unknown__":
            selected["provider"] = UNKNOWN_PROVIDER
        return Selection(owner=owner, window=window, filters=Filters.model_validate(selected))


class ListQuery(ReportQuery):
    limit: int = Field(default=20, ge=1, le=100)
    cursor: Continuation | None = None

    @model_validator(mode="after")
    def require_snapshot(self) -> Self:
        if self.cursor and not self.snapshot:
            raise ValueError("Cursor requires snapshot")
        return self


class SummaryQuery(ListQuery):
    group_by: Dimension | None = None

    @model_validator(mode="after")
    def require_group(self) -> Self:
        if self.cursor and not self.group_by:
            raise ValueError("Cursor requires grouping")
        return self


class OperationsQuery(ListQuery):
    order: Order = Order.DESC


class ConversationsQuery(ListQuery):
    q: str = Field(default="", max_length=128)


class Report(Model):
    snapshot: str
    as_of: datetime
    coverage: Literal["partial", "complete", "unavailable"]


class Discovery(Report):
    items: tuple[Harness, ...]


class WindowReport(Report):
    window: Window


class Results[T](WindowReport):
    items: tuple[T, ...]
    next_cursor: str | None
    limit: int


class Summary(Results[Group]):
    totals: Totals


class OperationDetail(Report):
    operation: Operation
    usage: Usage
    related_ids: tuple[str, ...]


class ConversationDetail(WindowReport):
    conversation: Conversation
