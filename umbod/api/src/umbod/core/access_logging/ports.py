from typing import Protocol

from .models import AccessLogRecord, AccessObservation


class AccessLogObserver(Protocol):
    def observe(self, observation: AccessObservation) -> None: ...


class AccessLogSink(Protocol):
    def write(self, record: AccessLogRecord) -> None: ...
