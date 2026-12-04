from dataclasses import dataclass
from enum import Enum

from umbod.core.signals import SignalPublisher
from umbod.core.telemetry import TelemetrySignal


class CollectorOutageCause(Enum):
    STDOUT_UNAVAILABLE = ("stdout_delivery", "stdout_unavailable")
    ANALYTICS_UNAVAILABLE = ("analytics_append", "analytics_unavailable")
    AUTHENTICATION_UNCONFIGURED = ("authentication", "authentication_unconfigured")
    VERIFIER_UNAVAILABLE = ("authentication", "verifier_unavailable")


@dataclass(frozen=True, slots=True)
class CollectorOutage:
    signal: TelemetrySignal
    cause: CollectorOutageCause

    def __post_init__(self) -> None:
        if not isinstance(self.signal, TelemetrySignal) or not isinstance(self.cause, CollectorOutageCause):
            raise ValueError("Invalid collector outage fields")
        if self.cause is CollectorOutageCause.ANALYTICS_UNAVAILABLE and self.signal is not TelemetrySignal.LOGS:
            raise ValueError("Analytics append only handles logs")


def get_collector_outage_publisher() -> SignalPublisher[CollectorOutage]:
    raise RuntimeError("Collector outage diagnostics are not installed")
