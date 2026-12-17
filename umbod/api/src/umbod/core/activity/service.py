from collections.abc import Callable
from datetime import datetime

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics.write_models import OwnedLog

from .collection import ArchiveMode, CollectionQuery, CollectionReport, CollectionWindow, collection_report
from .ports import CollectionReader


class CollectionService:
    def __init__(self, reader: CollectionReader, now: Callable[[], datetime]) -> None:
        self._reader = reader
        self._now = now

    async def get_collection(
        self, owner: OwnedLog, window: CollectionWindow, mode: ArchiveMode, selection: tuple[TelemetrySignal, ...],
    ) -> CollectionReport:
        captured = (TelemetrySignal.LOGS,) if mode == "logs_only" else tuple(TelemetrySignal)
        query = CollectionQuery(owner=owner, window=window, as_of=self._now(), signals=selection or captured)
        if mode == "disabled" or not set(query.signals).issubset(captured):
            return collection_report(query, mode, ())
        return collection_report(query, mode, await self._reader.read_collection(query))
