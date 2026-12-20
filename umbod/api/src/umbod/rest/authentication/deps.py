from typing import Annotated

from fastapi import Depends, HTTPException, Request

from umbod.config import AppConfig
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.callers import CallerContext
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.instance_configuration.dependencies import get_app_config

ADMIN_AUTHORIZED_STATE_KEY = "admin_authorized"
VERIFIED_ACCESS_CLAIMS_STATE_KEY = "verified_access_claims"
CALLER_CONTEXT_STATE_KEY = "caller_context"


def is_workspace_origin(request: Request, config: AppConfig) -> bool:
    origins = request.headers.getlist("origin")
    if (origins or request.method != "GET") and origins != [config.endpoints.site_base_url]:
        return False
    return request.headers.getlist("sec-fetch-site") in ([], ["none"], ["same-origin"])


def get_caller_context(request: Request) -> CallerContext:
    context = getattr(request.state, CALLER_CONTEXT_STATE_KEY, None)
    if not isinstance(context, CallerContext):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return context


def is_verified_caller(caller: CallerContext) -> bool:
    return caller.is_verified


def get_verified_access_claims(request: Request) -> JwtClaims:
    claims = getattr(request.state, VERIFIED_ACCESS_CLAIMS_STATE_KEY, None)
    if not isinstance(claims, JwtClaims):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return claims


def get_verified_administrator(
    config: Annotated[AppConfig, Depends(get_app_config)],
    verified_claims: Annotated[JwtClaims, Depends(get_verified_access_claims)],
) -> AdministratorPrincipal:
    claim = verified_claims.claims.get(config.admin_authentication.membership_claim)
    if not isinstance(claim, list):
        raise HTTPException(status_code=403, detail="Forbidden")
    return AdministratorPrincipal(
        memberships=tuple(value for value in claim if isinstance(value, str))
    )
