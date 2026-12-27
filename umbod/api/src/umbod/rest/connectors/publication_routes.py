from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from umbod.config import AppConfig
from umbod.core.administrator.connectors.publication import ConnectorPublication
from umbod.core.capabilities.descriptions import ConnectorKind
from umbod.core.capabilities.tools.names import PublicToolNameConflictError
from umbod.core.connectors.downstream_mcp.errors import (
    DownstreamConnectorConflictError,
    DownstreamConnectorNotFoundError,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import (
    PersonalOAuthSetupRequired,
)
from umbod.core.publishing import PublishState
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config

from .dependencies import get_connector_publishing_store
from .downstream_mcp.dependencies import (
    get_downstream_connector_publisher,
    get_downstream_connector_queries,
    get_downstream_stores,
)
from .downstream_mcp.errors import present_downstream_mcp_error
from .sdk.dependencies import sdk_administration, sdk_target
from .sdk.routes import SdkCatalogRoute
from .schemas import ConnectorPublicationResponse


class PublicationRoute(SdkCatalogRoute):
    validation_error_code = "invalid_publication_request"


router = APIRouter(prefix="/connectors/{connector_kind}/{connector_id}", tags=["connector publication"], route_class=PublicationRoute)
type Publication = ConnectorPublication[str] | ConnectorPublication[UUID]


async def get_publication(
    connector_kind: ConnectorKind, connector_id: str, request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> Publication:
    if connector_kind == "sdk":
        target = await sdk_target(connector_id, request, config, factories)
        return ConnectorPublication(await sdk_administration(target.catalog, factories, request), target.identifier)
    publishing = await get_connector_publishing_store(factories)
    stores = await get_downstream_stores(factories)
    downstream = get_downstream_connector_publisher(
        factories, stores, publishing, get_downstream_connector_queries(stores, publishing),
    )
    return ConnectorPublication(downstream, connector_id)


PublicationAccess = Annotated[Publication, Depends(get_publication)]


async def _apply(publication: Publication, request: Request, state: PublishState) -> ConnectorPublicationResponse:
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(422, detail={"code": "publication_body_not_allowed"})
    try:
        await publication.apply(state)
    except (DownstreamConnectorNotFoundError, PublicToolNameConflictError, DownstreamConnectorConflictError, PersonalOAuthSetupRequired) as error:
        raise present_downstream_mcp_error(error) from error
    return ConnectorPublicationResponse(connector_id=str(publication.connector_id), publication_status=state)


@router.post("/publish", response_model=ConnectorPublicationResponse)
async def publish_connector(publication: PublicationAccess, request: Request) -> ConnectorPublicationResponse:
    return await _apply(publication, request, "published")


@router.post("/unpublish", response_model=ConnectorPublicationResponse)
async def unpublish_connector(publication: PublicationAccess, request: Request) -> ConnectorPublicationResponse:
    return await _apply(publication, request, "unpublished")
