from typing import Annotated

from fastapi import Depends, FastAPI

from umbod.core.connectors.downstream_mcp.personal.oauth.diagnostics import PersonalOAuthFailureObserver
from umbod.core.diagnostics import ApplicationFailure, CorrelatedFailureContext, NoFailureContext
from umbod.core.diagnostics.oauth import PublishingOAuthFailureObserver
from umbod.core.signals import SignalPublisher
from umbod.tracing import current_trace


def oauth_correlation() -> CorrelatedFailureContext | NoFailureContext:
    active = current_trace()
    return CorrelatedFailureContext(active.trace_id, active.span_id) if active else NoFailureContext()


def get_oauth_application_failures() -> SignalPublisher[ApplicationFailure]:
    raise RuntimeError("OAuth application diagnostics are not composed")


def get_oauth_failure_observer(
    publisher: Annotated[SignalPublisher[ApplicationFailure], Depends(get_oauth_application_failures)],
) -> PersonalOAuthFailureObserver:
    return PublishingOAuthFailureObserver(publisher, oauth_correlation(), operation="authorize")


def get_setup_failure_observer(
    publisher: Annotated[SignalPublisher[ApplicationFailure], Depends(get_oauth_application_failures)],
) -> PersonalOAuthFailureObserver:
    return PublishingOAuthFailureObserver(publisher, oauth_correlation(), operation="validate_setup")


def install_oauth_diagnostics(app: FastAPI, publisher: SignalPublisher[ApplicationFailure]) -> None:
    def provide_application_failures() -> SignalPublisher[ApplicationFailure]:
        return publisher

    app.dependency_overrides[get_oauth_application_failures] = provide_application_failures
