import logging

from umbod.core.diagnostics import PublishingSignalFailureHandler
from umbod.core.signals import Signal
from umbod.logging import create_application_failure_signal

from .retention_events import ArchiveRetentionEvent, ArchiveRetentionOutcome


class ArchiveRetentionLoggingReceiver:
    def __call__(self, event: ArchiveRetentionEvent) -> None:
        logger = logging.getLogger("umbod.telemetry.analytics.retention")
        attributes = {
            "event.name": "telemetry.analytics.archive_retention",
            "component": "sqlite_analytics",
            "operation": "archive_retention",
            "outcome": event.outcome.value,
            "retention.failed_attempts": event.failed_attempts,
        }
        if event.outcome is ArchiveRetentionOutcome.FAILURE:
            attributes["reason"] = "analytics_unavailable"
            logger.warning("SQLite archive retention sweep failed", extra={"structured_attributes": attributes})
        else:
            logger.info("SQLite archive retention sweep recovered", extra={"structured_attributes": attributes})


def create_archive_retention_signal() -> Signal[ArchiveRetentionEvent]:
    signal = Signal[ArchiveRetentionEvent](
        PublishingSignalFailureHandler(create_application_failure_signal()),
    )
    signal.connect("telemetry.analytics.retention.logging", ArchiveRetentionLoggingReceiver())
    return signal
