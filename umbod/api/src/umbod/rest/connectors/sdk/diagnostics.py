from fastapi import FastAPI

from umbod.core.diagnostics import ApplicationFailure
from umbod.core.signals import SignalPublisher


def get_sdk_application_failures() -> SignalPublisher[ApplicationFailure]:
    raise RuntimeError("SDK connector diagnostics are not composed")


def install_sdk_diagnostics(app: FastAPI, failures: SignalPublisher[ApplicationFailure]) -> None:
    def provide_application_failures() -> SignalPublisher[ApplicationFailure]:
        return failures

    app.dependency_overrides[get_sdk_application_failures] = provide_application_failures
