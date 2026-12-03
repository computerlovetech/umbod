import asyncio
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import pytest

from umbod.core.usage.config import PersonalUsageConfig
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.usage.models import UnavailableUsageTool
from umbod.core.usage.models import UsageBatch, UsageKind, UsageOutcome, UsageRecord
from umbod.mcp.usage.statistics import UsageObservations
from umbod.mcp.usage.writer import UsageWriteBehind


class FailureCollector:
    def __init__(self) -> None:
        self.events: list[ApplicationFailure] = []

    def send(self, event: ApplicationFailure) -> None:
        self.events.append(event)


class MemoryUsageWriter:
    def __init__(self) -> None:
        self.batches: list[UsageBatch] = []
        self.pruned: list[date] = []
        self.failures_remaining = 0
        self.blocked = False
        self.attempted = asyncio.Event()
        self.release = asyncio.Event()

    async def append_usage(self, batch: UsageBatch) -> None:
        self.batches.append(batch)
        self.attempted.set()
        if self.blocked:
            await self.release.wait()
        if self.failures_remaining:
            self.failures_remaining -= 1
            raise RuntimeError('SECRET backend failure')

    async def prune_usage(self, before: date) -> None:
        self.pruned.append(before)


@dataclass
class UsageHarness:
    settings: PersonalUsageConfig
    writer: MemoryUsageWriter
    failures: FailureCollector
    delays: list[float]
    runtime: UsageWriteBehind


@pytest.fixture
def usage_settings() -> PersonalUsageConfig:
    return PersonalUsageConfig(queue_capacity=4, batch_size=2, flush_interval_seconds=0.001,
                               shutdown_timeout_seconds=0.02, write_timeout_seconds=0.01)


@pytest.fixture
def usage_writer() -> MemoryUsageWriter:
    return MemoryUsageWriter()


@pytest.fixture
def usage_failures() -> FailureCollector:
    return FailureCollector()


@pytest.fixture
def harness(
    usage_settings: PersonalUsageConfig, usage_writer: MemoryUsageWriter, usage_failures: FailureCollector,
) -> UsageHarness:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)

    runtime = UsageWriteBehind(usage_settings, usage_writer, UsageObservations(usage_failures, lambda: 0.0),
                              lambda: asyncio.get_running_loop().time(), sleep)
    return UsageHarness(usage_settings, usage_writer, usage_failures, delays, runtime)


@pytest.fixture
def record() -> UsageRecord:
    return UsageRecord(tool=UnavailableUsageTool(kind='unavailable'), event_id=UUID(int=1), owner_id='a' * 64,
                       occurred_at_unix_nano=1_735_689_600_000_000_000,
                       observed_at_unix_nano=1_735_689_600_000_000_000,
                       kind=UsageKind.TOOL, outcome=UsageOutcome.SUCCESS,
                       duration_ms=1.0, service_name='test', trace_id='', span_id='')
