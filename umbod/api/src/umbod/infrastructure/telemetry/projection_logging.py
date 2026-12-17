import logging

from umbod.core.diagnostics import PublishingSignalFailureHandler
from umbod.core.signals import Signal
from umbod.core.telemetry.processing import ProcessingOutcome
from umbod.logging import create_application_failure_signal


def _report_failure(outcome: ProcessingOutcome) -> None:
    logging.getLogger("umbod.telemetry.analytics.projection").warning(
        "Telemetry projection interrupted",
        extra={"structured_attributes": {
            "event.name": "telemetry.analytics.projection",
            "component": "telemetry_analytics",
            "operation": "project_receipt",
            "outcome": outcome.value,
        }},
    )


def create_projection_failure_signal() -> Signal[ProcessingOutcome]:
    signal = Signal[ProcessingOutcome](PublishingSignalFailureHandler(create_application_failure_signal()))
    signal.connect("telemetry.analytics.projection.logging", _report_failure)
    return signal
