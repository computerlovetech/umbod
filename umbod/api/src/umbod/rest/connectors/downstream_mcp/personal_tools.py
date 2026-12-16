from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import ConfigDict, Field

from umbod.proxies import Model
from umbod.core.capabilities.tools.names import PublicToolIdentitySource
from umbod.core.connectors.downstream_mcp.personal.tools import PersonalToolPolicyConflict, PersonalToolPolicyUnavailable
from umbod.core.connectors.downstream_mcp.personal.tools.activation import (
    ActivatePersonalTools, PersonalToolActivation, PersonalToolReview, PersonalTools,
)
from umbod.core.connectors.downstream_mcp.personal.tools.ports import PersonalToolAdministration
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_stores, get_public_tool_identity_source
from umbod.rest.connectors.downstream_mcp.personal_validation import PersonalConfigurationValidationRoute
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


class ActivatePersonalToolsRequest(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_revision: str = Field(min_length=1, max_length=128)
    operations: tuple[PersonalToolActivation, ...] = Field(min_length=1, max_length=256)


def get_personal_tool_review(
    connector_id: str, response: Response,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> PersonalToolReview:
    settings = factories.settings.personal_connections
    if not settings.enabled:
        raise HTTPException(status_code=404, detail={"code": "personal_connections_unavailable"})
    response.headers["Cache-Control"] = "no-store"
    return PersonalToolReview(connector_id=connector_id, namespace=settings.identity_namespace)


def get_personal_tool_administration(
    stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)],
) -> PersonalToolAdministration:
    return stores.personal_tool_administration


router = APIRouter(route_class=PersonalConfigurationValidationRoute)
Review = Annotated[PersonalToolReview, Depends(get_personal_tool_review)]
Administration = Annotated[PersonalToolAdministration, Depends(get_personal_tool_administration)]


@router.get("/{connector_id}/personal-tools", response_model=PersonalTools)
async def get_personal_tools(query: Review, store: Administration) -> PersonalTools:
    try:
        return await store.review(query)
    except PersonalToolPolicyUnavailable:
        raise HTTPException(status_code=404, detail={"code": "personal_tools_unavailable"}) from None


@router.put("/{connector_id}/personal-tools", response_model=PersonalTools)
async def activate_personal_tools(
    query: Review, request: ActivatePersonalToolsRequest, store: Administration,
    identities: Annotated[PublicToolIdentitySource, Depends(get_public_tool_identity_source)],
) -> PersonalTools:
    try:
        return await store.activate(ActivatePersonalTools(
            connector_id=query.connector_id, namespace=query.namespace, expected_revision=request.expected_revision,
            operations=request.operations, native_identities=await identities.identities(),
        ))
    except PersonalToolPolicyConflict:
        raise HTTPException(status_code=409, detail={"code": "personal_tools_conflict"}) from None
    except PersonalToolPolicyUnavailable:
        raise HTTPException(status_code=404, detail={"code": "personal_tools_unavailable"}) from None
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "invalid_personal_tool_configuration"}) from None
