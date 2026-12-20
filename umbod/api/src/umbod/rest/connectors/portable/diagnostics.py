from fastapi import FastAPI

from umbod.core.diagnostics import ApplicationFailure
from umbod.core.signals import SignalPublisher


def get_portable_application_failures() -> SignalPublisher[ApplicationFailure]:
    raise RuntimeError("Portable connector diagnostics are not composed")


def install_portable_diagnostics(app: FastAPI, failures: SignalPublisher[ApplicationFailure]) -> None:
    def provide_application_failures() -> SignalPublisher[ApplicationFailure]:
        return failures

    app.dependency_overrides[get_portable_application_failures] = provide_application_failures
