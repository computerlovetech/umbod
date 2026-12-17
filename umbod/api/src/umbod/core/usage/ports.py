from datetime import date
from typing import Protocol

from .models import OwnedUsageWindow, UsageBatch, UsageSummary


class UsageWriter(Protocol):
    async def append_usage(self, batch: UsageBatch) -> None: ...


class UsageRetentionStore(Protocol):
    async def prune_usage(self, before: date) -> None: ...


class UsageWindowReader(Protocol):
    async def count_window(self, query: OwnedUsageWindow) -> UsageSummary: ...
