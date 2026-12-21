from collections.abc import Callable
from typing import Annotated, NamedTuple

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse

from umbod.config import AppConfig
from umbod.core.callers import CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.connectors.downstream_mcp.adapters.identity import machine_identity
from umbod.hosting import review_host
from umbod.review_descriptors import ReviewDescriptor
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.authentication.deps import get_caller_context, get_verified_access_claims, is_workspace_origin
from umbod.rest.instance_configuration.dependencies import get_app_config

from .portable.setup_dependencies import is_workspace_caller
from .portable.setup_errors import setup_not_found


Config = Annotated[AppConfig, Depends(get_app_config)]
Caller = Annotated[CallerContext, Depends(get_caller_context)]


class Reviewer(NamedTuple):
    subject: str
    issuer: str


def workspace_reviewer(
    request: Request, config: Config, caller: Caller,
    claims: Annotated[JwtClaims, Depends(get_verified_access_claims)],
) -> Reviewer:
    if not is_workspace_caller(request, caller, config) or machine_identity(claims.claims):
        raise setup_not_found()
    subject = caller.subject
    if not isinstance(subject, SubjectIdentity) or not isinstance(subject.issuer, DeclaredIssuer):
        raise setup_not_found()
    if not subject.subject.strip() or not subject.issuer.value.strip():
        raise setup_not_found()
    return Reviewer(subject=subject.subject, issuer=subject.issuer.value)


def require_workspace_origin(request: Request, config: Config) -> None:
    if not is_workspace_origin(request, config):
        raise setup_not_found()


def require_shell_navigation(request: Request, config: Config) -> None:
    if "origin" not in request.headers and request.headers.getlist("sec-fetch-mode") == ["navigate"]:
        return
    require_workspace_origin(request, config)


def browser_shell(descriptor: ReviewDescriptor) -> Callable[[], HTMLResponse]:
    def response() -> HTMLResponse:
        html = review_host.browser_html(descriptor)
        if html is None:
            raise setup_not_found()
        return HTMLResponse(html)

    return response
