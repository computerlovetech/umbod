from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.requests import ClientDisconnect

from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    DynamicConfidentialOAuthClient, PersonalOAuthSettings, PreconfiguredConfidentialOAuthClient,
)
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.connectors.portable.request_body import RequestTooLarge, decode_json_object, read_bounded_body
from umbod.rest.connectors.portable.setup_errors import invalid_setup_request


Factories = Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)]


def require_personal_configuration_available(factories: Factories) -> None:
    if not factories.settings.personal_connections.enabled:
        raise HTTPException(status_code=404, detail={"code": "personal_connections_unavailable"})


def require_confidential_encryption(
    settings: PersonalOAuthSettings, factories: ConnectorApiDependencyFactories,
) -> None:
    if (
        isinstance(settings.client, (PreconfiguredConfidentialOAuthClient, DynamicConfidentialOAuthClient))
        and not factories.settings.connector_security.configuration_secret.strip()
    ):
        raise HTTPException(status_code=422, detail={"code": "personal_oauth_encryption_required"})


def validate_json_body(request: Request, body: bytes) -> None:
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].partition(";")[0].strip().lower() != "application/json":
        raise invalid_setup_request()
    try:
        decode_json_object(body)
    except (ValueError, RecursionError):
        raise invalid_setup_request() from None


async def _read_handoff(request: Request) -> None:
    try:
        body = await read_bounded_body(request, 131072)
    except ClientDisconnect:
        raise invalid_setup_request() from None
    if isinstance(body, RequestTooLarge):
        raise invalid_setup_request()
    validate_json_body(request, body)
    request._body = body


class PersonalConfigurationValidationRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()
        error_code = next((code for suffix, code in (
            ("/personal-oauth", "invalid_personal_oauth_configuration"),
            ("/personal-tools", "invalid_personal_tool_configuration"),
        ) if self.path.endswith(suffix)), "")
        personal_write = bool(error_code) and bool(self.methods & {"POST", "PUT"})

        async def sanitized_handler(request: Request) -> Response:
            handoff = request.method == "POST" and "x-umbod-setup-id" in request.headers
            private = {"Cache-Control": "no-store"}
            try:
                if handoff:
                    await _read_handoff(request)
                response = await handler(request)
            except HTTPException as error:
                if handoff:
                    error.headers = {**(error.headers or {}), **private}
                raise
            except RequestValidationError:
                if not personal_write and not handoff:
                    raise
                return JSONResponse(
                    status_code=422,
                    content={"detail": {"code": error_code or "invalid_downstream_setup"}},
                    headers=private,
                )
            if handoff:
                response.headers.update(private)
            return response

        return sanitized_handler
