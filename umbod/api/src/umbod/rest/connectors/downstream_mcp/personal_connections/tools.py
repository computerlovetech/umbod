from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import ConfigDict

from umbod.core.diagnostics import ApplicationFailure
from umbod.core.signals import SignalPublisher
from umbod.proxies import Model
from umbod.infrastructure import create_personal_mcp_transport
from umbod.core.connectors.downstream_mcp.management import utc_clock
from umbod.core.connectors.downstream_mcp.personal.connections import (
    PersonalAuthorizationHealthUnavailable,
    PersonalCaller,
    PersonalConnectionKey,
    PersonalConnectorUnavailable,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshService
from umbod.core.connectors.downstream_mcp.personal.tools import (
    PersonalMcpTransport,
    PersonalRenewalTemporary,
    PersonalRuntimeAuthorizationQuery,
    PersonalRuntimeUnavailable,
    PersonalToolDiscoveryService,
    PersonalToolPolicyUnavailable,
)
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_stores

from .dependencies import Factories, get_personal_caller
from .oauth_diagnostics import get_oauth_application_failures
from .oauth_policy import OAuthPolicy
from .refresh_dependencies import get_personal_refresh_service


class DiscoverPersonalToolsRequest(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)


def get_personal_tool_transport(
    policy: OAuthPolicy,
    factories: Factories,
    application_failures: Annotated[SignalPublisher[ApplicationFailure], Depends(get_oauth_application_failures)],
) -> PersonalMcpTransport:
    if not policy.enabled:
        raise HTTPException(status_code=404, detail={"code": "personal_oauth_unavailable"})
    return create_personal_mcp_transport(
        require_public_ip=factories.settings.mcp.require_public_ip, application_failures=application_failures,
    )


def get_personal_tool_discovery(
    renewal: Annotated[PersonalRefreshService, Depends(get_personal_refresh_service)],
    stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)],
    transport: Annotated[PersonalMcpTransport, Depends(get_personal_tool_transport)],
) -> PersonalToolDiscoveryService:
    return PersonalToolDiscoveryService(stores.personal_runtime_credentials, stores.personal_tool_access, transport, utc_clock, renewal=renewal)


router = APIRouter(prefix="/connectors/mcp", tags=["personal-mcp-connections"])


async def validate_discovery_body(request: Request) -> None:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 4096:
            raise HTTPException(status_code=422, detail={"code": "invalid_personal_tools_request"})
    try:
        DiscoverPersonalToolsRequest.model_validate_json(bytes(body))
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "invalid_personal_tools_request"}) from None


@router.post("/{connector_id}/tools/discovery", status_code=204)
async def discover_personal_tools(
    connector_id: str, request: Request,
    caller: Annotated[PersonalCaller, Depends(get_personal_caller)],
    discovery: Annotated[PersonalToolDiscoveryService, Depends(get_personal_tool_discovery)],
) -> Response:
    await validate_discovery_body(request)
    owner = caller.principal
    try:
        await discovery.discover(PersonalRuntimeAuthorizationQuery(key=PersonalConnectionKey(principal=owner, connector_id=connector_id), group_ids=caller.groups.group_ids, now=utc_clock()))
    except PersonalConnectorUnavailable:
        raise HTTPException(status_code=404, detail={"code": "personal_connector_not_found"}, headers={"Cache-Control": "no-store"}) from None
    except PersonalAuthorizationHealthUnavailable:
        raise HTTPException(status_code=503, detail={"code": "personal_authorization_health_unavailable"}, headers={"Cache-Control": "no-store"}) from None
    except PersonalRenewalTemporary:
        raise HTTPException(status_code=503, detail={"code": "personal_refresh_unavailable"}, headers={"Cache-Control": "no-store"}) from None
    except (PersonalRuntimeUnavailable, PersonalToolPolicyUnavailable):
        raise HTTPException(status_code=409, detail={"code": "personal_tool_discovery_unavailable"}) from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
