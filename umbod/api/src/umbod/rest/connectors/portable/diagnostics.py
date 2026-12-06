from typing import Annotated

from fastapi import Depends, FastAPI

from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, NoFailureContext
from umbod.core.signals import SignalPublisher


class PortableReadinessDiagnostics:
    def __init__(self, failures: SignalPublisher[ApplicationFailure]) -> None:
        self._failures = failures

    def report_unavailable(self) -> None:
        kind = ApplicationFailureKind.PORTABLE_READINESS_RECHECK
        _, component, operation, reason = kind.value
        self._failures.send(ApplicationFailure(
            kind=kind,
            attributes=(
                ("event.name", "application.failure"),
                ("component", component),
                ("operation", operation),
                ("reason", reason),
                ("outcome", "failure"),
                ("failure.origin", "internal"),
            ),
            correlation=NoFailureContext(),
        ))


def get_portable_application_failures() -> SignalPublisher[ApplicationFailure]:
    raise RuntimeError("Portable connector diagnostics are not composed")


def _get_readiness_diagnostics(
    failures: Annotated[SignalPublisher[ApplicationFailure], Depends(get_portable_application_failures)],
) -> PortableReadinessDiagnostics:
    return PortableReadinessDiagnostics(failures)


PortableRecheckDiagnostics = Annotated[PortableReadinessDiagnostics, Depends(_get_readiness_diagnostics)]


def install_portable_diagnostics(app: FastAPI, failures: SignalPublisher[ApplicationFailure]) -> None:
    def provide_application_failures() -> SignalPublisher[ApplicationFailure]:
        return failures

    app.dependency_overrides[get_portable_application_failures] = provide_application_failures
