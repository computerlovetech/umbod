from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from pydantic import Field

from .analytics import TelemetryAnalyticsUnavailable
from .analytics.write_models import ArchiveSource
from .genai import Activity, Disposition
from .genai.metrics import MetricPoint
from .models import TelemetrySignal


class Receipt(ArchiveSource):
    id: int = Field(strict=True, gt=0)
    signal: TelemetrySignal


@dataclass(frozen=True, slots=True)
class Projection:
    position: int
    resource_index: int
    scope_index: int
    record_index: int
    point_index: int
    result: Activity | MetricPoint | Disposition = field(repr=False)


@dataclass(frozen=True, slots=True)
class Claim:
    receipt: Receipt
    token: str = field(repr=False)
    attempt: int


@dataclass(frozen=True, slots=True)
class Idle:
    pass


class ProjectionStore(Protocol):
    async def claim(self) -> Claim | Idle: ...

    async def complete(self, claim: Claim, projections: tuple[Projection, ...]) -> bool: ...

    async def fail(self, claim: Claim) -> bool: ...

    async def retry(self, receipt_id: int) -> bool: ...


class ProcessingOutcome(StrEnum):
    IDLE = "idle"
    COMPLETED = "completed"
    FAILED = "failed"
    SUPERSEDED = "superseded"
    UNAVAILABLE = "unavailable"


class ReceiptProcessor:
    def __init__(
        self, store: ProjectionStore, project: Callable[[Receipt], Awaitable[tuple[Projection, ...]]],
    ) -> None:
        self._store = store
        self._project = project

    async def process_one(self) -> ProcessingOutcome:
        try:
            claim = await self._store.claim()
            if isinstance(claim, Idle):
                return ProcessingOutcome.IDLE
            return await self._process(claim)
        except TelemetryAnalyticsUnavailable:
            return ProcessingOutcome.UNAVAILABLE

    async def _process(self, claim: Claim) -> ProcessingOutcome:
        try:
            projections = await self._project(claim.receipt)
        except ValueError:
            if await self._store.fail(claim):
                return ProcessingOutcome.FAILED
            return ProcessingOutcome.SUPERSEDED
        if await self._store.complete(claim, projections):
            return ProcessingOutcome.COMPLETED
        return ProcessingOutcome.SUPERSEDED
