from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.factory import configured_personal_oauth_metadata_provider
from umbod.core.connectors.downstream_mcp.personal.oauth.authorization import (
    PersonalOAuthProviderFailure,
    PersonalOAuthProviderUnsupported,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.metadata import DiscoverPersonalOAuthMetadata, PersonalOAuthMetadataProvider, PersonalOAuthMetadataResult
from umbod.rest.connectors.portable.setup_dependencies import require_setup_access
from umbod.rest.connectors.portable.setup_errors import invalid_setup_request
from .personal_validation import Factories, require_personal_configuration_available, validate_json_body
from .review_access import Caller, Config, require_review_actor
from .preview_validation import BoundedPreviewRoute


class MetadataValidationRoute(BoundedPreviewRoute):
    @staticmethod
    def invalid_input_detail() -> dict[str, str]:
        return {"code": "personal_oauth_discovery_failed", "stage": "discovery", "reason": "invalid_response"}


async def require_metadata_request(request: Request, config: Config, caller: Caller) -> None:
    if "x-umbod-setup-id" in request.headers:
        raise invalid_setup_request()
    require_review_actor(request, config, caller)
    if any(header in request.headers for header in ("origin", "sec-fetch-site", "cookie", "x-umbod-web-request")):
        require_setup_access(request, config, caller)
        if request.headers.getlist("x-umbod-web-request") != ["1"]:
            raise invalid_setup_request()
    validate_json_body(request, await request.body())


async def get_metadata_provider(factories: Factories) -> AsyncIterator[PersonalOAuthMetadataProvider]:
    async with configured_personal_oauth_metadata_provider(require_public_ip=factories.settings.mcp.require_public_ip) as provider:
        yield provider


router = APIRouter(
    route_class=MetadataValidationRoute,
    dependencies=[Depends(require_personal_configuration_available), Depends(require_metadata_request)],
)


@router.post("/personal-oauth/discovery", response_model=PersonalOAuthMetadataResult)
async def discover_metadata(
    command: DiscoverPersonalOAuthMetadata,
    provider: Annotated[PersonalOAuthMetadataProvider, Depends(get_metadata_provider)],
) -> PersonalOAuthMetadataResult:
    try:
        return await provider.discover(command)
    except (PersonalOAuthProviderUnsupported, PersonalOAuthProviderFailure) as error:
        raise HTTPException(
            status_code=422 if isinstance(error, PersonalOAuthProviderUnsupported) else 502,
            detail={"code": "personal_oauth_discovery_failed", "stage": error.evidence.stage, "reason": error.evidence.reason},
            headers={"Cache-Control": "no-store"},
        ) from None
