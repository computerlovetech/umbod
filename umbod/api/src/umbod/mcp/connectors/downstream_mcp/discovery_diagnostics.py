from enum import StrEnum

from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, NoFailureContext
from umbod.core.diagnostics.models import FailureAttribute


class DiscoverySweepStage(StrEnum):
    CONNECTOR_LISTING = "connector_listing"
    SWEEP = "sweep"
    WAIT_FOR_TICK = "wait_for_tick"


class DiscoverySweepFailureReason(StrEnum):
    PERSISTENCE_BUSY = "persistence_busy"
    UNEXPECTED_TASK_EXIT = "unexpected_task_exit"


def discovery_sweep_failure(
    stage: DiscoverySweepStage, reason: DiscoverySweepFailureReason,
) -> ApplicationFailure:
    kind = (
        ApplicationFailureKind.DOWNSTREAM_DISCOVERY_TASK_EXIT
        if reason is DiscoverySweepFailureReason.UNEXPECTED_TASK_EXIT
        else ApplicationFailureKind.DOWNSTREAM_DISCOVERY
    )
    _, component, _, _ = kind.value
    attributes: tuple[tuple[FailureAttribute, str], ...] = (
        ("event.name", "application.failure"),
        ("component", component),
        ("operation", "periodic_discovery"),
        ("outcome", "failure"),
        ("failure.origin", "internal"),
        ("reason", reason.value),
        ("discovery.reason", reason.value),
        ("discovery.stage", stage.value),
    )
    return ApplicationFailure(kind=kind, attributes=attributes, correlation=NoFailureContext())
