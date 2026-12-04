import logging
from collections.abc import Callable
from threading import Lock

from umbod.logging import COLLECTOR_OUTAGE_LOGGER
from umbod.rest.telemetry.outages import CollectorOutage


class CollectorOutageLoggingReceiver:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = Lock()
        self._next_emission: dict[CollectorOutage, float] = {}

    def __call__(self, event: CollectorOutage) -> None:
        with self._lock:
            now = self._clock()
            if now < self._next_emission.get(event, float("-inf")):
                return
            self._next_emission[event] = now + 60

        stage, reason = event.cause.value
        logging.getLogger(COLLECTOR_OUTAGE_LOGGER).error(
            "OTLP export unavailable",
            extra={
                "structured_attributes": {
                    "telemetry.signal": event.signal.value,
                    "telemetry.stage": stage,
                    "telemetry.reason": reason,
                }
            },
        )
