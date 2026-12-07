from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from umbod.core.diagnostics import (
    ApplicationFailure,
    ApplicationFailureKind,
    CorrelatedFailureContext,
    NoFailureContext,
    capture_application_failure,
)
from umbod.core.signals import SignalPublisher
from umbod.http_metadata import current_request_id
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories

from .oauth_callback import callback_response, router
from .oauth_diagnostics import install_oauth_diagnostics
from .oauth_policy import PersonalOAuthPolicy, get_personal_oauth_policy


class _CallbackResponseMiddleware:
    def __init__(
        self, app: ASGIApp, return_destination: str, application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        self._app = app
        self._return_destination = return_destination
        self._application_failures = application_failures

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        response_started = False

        async def send_allowed_response(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start" and message["status"] in (200, 400):
                response_started = True
            if response_started:
                await send(message)

        try:
            await self._app(scope, receive, send_allowed_response)
        except Exception as error:
            self._report_failure(error)
            if response_started:
                raise
        if not response_started:
            await callback_response(400, self._return_destination)(scope, receive, send)

    def _report_failure(self, error: Exception) -> None:
        request_id = current_request_id()
        context = CorrelatedFailureContext(request_id, None) if request_id is not None else NoFailureContext()
        evidence = capture_application_failure(ApplicationFailureKind.PERSONAL_OAUTH, error, context)
        self._application_failures.send(ApplicationFailure(
            kind=evidence.kind,
            attributes=(*evidence.attributes, ("oauth.reason", "unexpected_failure")),
            correlation=evidence.correlation,
        ))


def create_personal_oauth_callback_app(
    dependency_factories: ConnectorApiDependencyFactories,
    policy: PersonalOAuthPolicy,
    application_failures: SignalPublisher[ApplicationFailure],
) -> FastAPI:
    return_destination = dependency_factories.settings.endpoints.site_base_url.rstrip("/") + "/dashboard"
    callback_app = FastAPI(
        title="umbod-personal-oauth-callback", docs_url=None, redoc_url=None,
        openapi_url=None, redirect_slashes=False,
    )
    callback_app.include_router(router)
    install_oauth_diagnostics(callback_app, application_failures)

    def provide_dependency_factories() -> ConnectorApiDependencyFactories:
        return dependency_factories

    def provide_personal_oauth_policy() -> PersonalOAuthPolicy:
        return policy

    callback_app.dependency_overrides[get_connector_api_dependency_factories] = provide_dependency_factories
    callback_app.dependency_overrides[get_personal_oauth_policy] = provide_personal_oauth_policy

    callback_app.add_middleware(
        _CallbackResponseMiddleware, return_destination=return_destination, application_failures=application_failures,
    )

    return callback_app
