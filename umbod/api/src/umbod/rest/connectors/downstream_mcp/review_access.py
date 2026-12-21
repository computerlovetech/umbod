from typing import Annotated

from fastapi import Depends, HTTPException, Request

from umbod.core.connectors.downstream_mcp.setup_identity import SetupActor
from umbod.rest.authentication.deps import get_verified_access_claims
from umbod.rest.connectors.portable.setup_errors import setup_not_found
from umbod.rest.connectors.review_shell import Caller, Config, workspace_reviewer
from umbod.rest.system_settings.dependencies import require_settings_administrator


def require_review_actor(request: Request, config: Config, caller: Caller) -> SetupActor:
    if request.scope["query_string"] or ("setup_id" in request.path_params and "x-umbod-setup-id" in request.headers):
        raise setup_not_found()
    sensitive = (
        "authorization", config.admin_authentication.jwt_header_name, "content-type",
        "x-umbod-web-request", "sec-fetch-mode", "sec-fetch-site",
    )
    if any(len(request.headers.getlist(header)) > 1 for header in sensitive):
        raise setup_not_found()
    claims = get_verified_access_claims(request)
    require_settings_administrator(request, config, claims)
    human = workspace_reviewer(request, config, caller, claims)
    return SetupActor(workspace_origin=config.endpoints.site_base_url, issuer=human.issuer, subject=human.subject)


def optional_review_actor(request: Request, config: Config, caller: Caller) -> SetupActor | None:
    if request.method == "POST" and request.headers.getlist("x-umbod-web-request") != ["1"]:
        return None
    try:
        return require_review_actor(request, config, caller)
    except HTTPException:
        return None


ReviewActor = Annotated[SetupActor | None, Depends(optional_review_actor)]
