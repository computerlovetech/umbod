import logging

from umbod.core.diagnostics import PublishingSignalFailureHandler
from umbod.core.signals import Signal
from umbod.logging import create_application_failure_signal

from .retention_events import ArchiveRetentionEvent, ArchiveRetentionOutcome


class ArchiveRetentionLoggingReceiver:
    def __init__(self, backend: str) -> None:
        self._backend = backend

    def __call__(self, event: ArchiveRetentionEvent) -> None:
        logger = logging.getLogger("umbod.telemetry.analytics.retention")
        attributes = {
            "event.name": "telemetry.analytics.archive_retention",
            "component": f"{self._backend.lower()}_analytics",
            "operation": "archive_retention",
            "outcome": event.outcome.value,
            "retention.failed_attempts": event.failed_attempts,
        }
        if event.outcome is ArchiveRetentionOutcome.FAILURE:
            attributes["reason"] = "analytics_unavailable"
            logger.warning("Analytics archive retention sweep failed", extra={"structured_attributes": attributes})
        else:
            logger.info("Analytics archive retention sweep recovered", extra={"structured_attributes": attributes})


def create_archive_retention_signal() -> Signal[ArchiveRetentionEvent]:
    return retention_signal_for("SQLite")


def retention_signal_for(backend: str) -> Signal[ArchiveRetentionEvent]:
    signal = Signal[ArchiveRetentionEvent](
        PublishingSignalFailureHandler(create_application_failure_signal()),
    )
    signal.connect("telemetry.analytics.retention.logging", ArchiveRetentionLoggingReceiver(backend))
    return signal
