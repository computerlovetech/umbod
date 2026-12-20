from typing import Protocol

from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import ReportProjection

from .write_models import ArchivedSignalBatch, LogAppendBatch


class TelemetryAnalyticsReader(Protocol):
    async def projection(self, owner: OwnerScope, watermark: int) -> ReportProjection: ...


class TelemetryAnalyticsWriter(Protocol):
    async def append_signal(self, batch: ArchivedSignalBatch) -> None: ...

    async def append_logs(self, batch: LogAppendBatch) -> None: ...


class TelemetryAnalyticsRuntime(Protocol):
    async def ensure_ready(self) -> None: ...

    async def shutdown(self) -> None: ...

    def create_reader(self) -> TelemetryAnalyticsReader: ...

    def create_writer(self) -> TelemetryAnalyticsWriter: ...
