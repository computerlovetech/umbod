from datetime import timedelta
from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, PositiveInt, model_validator

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics.models import TimeRange, UtcDatetime
from umbod.core.telemetry.analytics.write_models import OwnedLog

from umbod.proxies import Model

ArchiveMode = Literal["disabled", "logs_only", "all_signals"]


class CollectionModel(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CollectionWindow(TimeRange):
    @model_validator(mode="after")
    def bounded(self) -> Self:
        if self.end - self.start > timedelta(days=90):
            raise ValueError("Collection windows cannot exceed 90 days")
        return self


class CollectionQuery(CollectionModel):
    owner: OwnedLog
    window: CollectionWindow
    as_of: UtcDatetime
    signals: Annotated[tuple[TelemetrySignal, ...], Field(min_length=1, max_length=len(TelemetrySignal))]


class ReceiptBucket(CollectionModel):
    signal: TelemetrySignal
    state: Literal["pending", "processing", "completed", "failed"]
    count: PositiveInt
    first_receipt_at: UtcDatetime
    last_receipt_at: UtcDatetime


class CollectionReport(CollectionModel):
    archive_mode: ArchiveMode
    as_of: UtcDatetime
    window: CollectionWindow
    coverage: Literal["partial", "unavailable"]
    gaps: Literal["unavailable"]
    harness_attribution: Literal["unavailable"]
    dispositions: Literal["unavailable"]
    receipts: tuple[ReceiptBucket, ...]
    last_receipt_at: UtcDatetime | None
    oldest_pending_age_seconds: Annotated[float, Field(ge=0)] | None


def collection_report(
    query: CollectionQuery, mode: ArchiveMode, receipts: tuple[ReceiptBucket, ...],
) -> CollectionReport:
    return CollectionReport(
        archive_mode=mode, as_of=query.as_of, window=query.window,
        coverage="partial" if receipts else "unavailable",
        gaps="unavailable", harness_attribution="unavailable", dispositions="unavailable",
        receipts=receipts,
        last_receipt_at=max((row.last_receipt_at for row in receipts), default=None),
        oldest_pending_age_seconds=max((
            (query.as_of - row.first_receipt_at).total_seconds()
            for row in receipts if row.state == "pending"
        ), default=None),
    )
