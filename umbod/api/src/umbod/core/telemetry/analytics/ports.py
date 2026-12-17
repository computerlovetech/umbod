from typing import Protocol

from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import ReportProjection

from .models import LogCountQuery, LogCountResult
from .write_models import ArchivedSignalBatch, LogAppendBatch


class TelemetryAnalyticsReader(Protocol):
    async def projection(self, owner: OwnerScope, watermark: int) -> ReportProjection: ...

    async def count_logs(self, query: LogCountQuery) -> LogCountResult: ...


class TelemetryAnalyticsWriter(Protocol):
    async def append_signal(self, batch: ArchivedSignalBatch) -> None: ...

    async def append_logs(self, batch: LogAppendBatch) -> None: ...


class TelemetryAnalyticsRuntime(Protocol):
    async def ensure_ready(self) -> None: ...

    async def shutdown(self) -> None: ...

    def create_reader(self) -> TelemetryAnalyticsReader: ...

    def create_writer(self) -> TelemetryAnalyticsWriter: ...
