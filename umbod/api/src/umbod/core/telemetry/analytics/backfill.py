from typing import Annotated, Protocol

from pydantic import Field, StrictInt

from .models import TimeRange
from .replay import ReplayBatch, ReplaySummary


class BackfillWindow(TimeRange):
    limit: Annotated[StrictInt, Field(ge=1, lt=2**63 - 1)]


class BackfillSelectionLimitExceeded:
    __slots__ = ()


type BackfillSelectionResult = tuple[ReplayBatch, ...] | BackfillSelectionLimitExceeded


class LogArchiveBackfillStore(Protocol):
    async def select(self, window: BackfillWindow) -> BackfillSelectionResult: ...

    async def preview(self, batch: ReplayBatch) -> ReplaySummary: ...

    async def apply(self, batch: ReplayBatch) -> ReplaySummary: ...
