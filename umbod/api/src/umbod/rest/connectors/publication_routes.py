from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from umbod.config import AppConfig
from umbod.core.administrator.connectors.publication import (
    ConnectorPublication,
    NativeConnectorPublisher,
)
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
    get_public_tool_identity_source,
)
from .downstream_mcp.errors import present_downstream_mcp_error
from .native.dependencies import (
    get_connector_current_configuration_store,
    get_connector_registry,
)
from .portable.dependencies import portable_administration, portable_target
from .portable.routes import PortableCatalogRoute
from .schemas import ConnectorPublicationResponse


class PublicationRoute(PortableCatalogRoute):
    validation_error_code = "invalid_publication_request"


router = APIRouter(prefix="/connectors/{connector_kind}/{connector_id}", tags=["connector publication"], route_class=PublicationRoute)
type Publication = ConnectorPublication[str] | ConnectorPublication[UUID]


async def get_publication(
    connector_kind: ConnectorKind, connector_id: str, request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> Publication:
    if connector_kind == "portable":
        target = await portable_target(connector_id, request, config, factories)
        return ConnectorPublication(await portable_administration(target.catalog, factories, request), target.identifier)
    registry = get_connector_registry(factories)
    publishing = await get_connector_publishing_store(factories)
    if connector_kind == "native":
        native = NativeConnectorPublisher(registry, await get_connector_current_configuration_store(factories), publishing)
        return ConnectorPublication(native, connector_id)
    stores = await get_downstream_stores(factories)
    downstream = get_downstream_connector_publisher(
        factories, stores, publishing, get_downstream_connector_queries(stores, publishing),
        get_public_tool_identity_source(registry),
    )
    return ConnectorPublication(downstream, connector_id)


PublicationAccess = Annotated[Publication, Depends(get_publication)]


async def _apply(publication: Publication, request: Request, state: PublishState) -> ConnectorPublicationResponse | JSONResponse:
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(422, detail={"code": "publication_body_not_allowed"})
    try:
        rejection = await publication.apply(state)
    except (DownstreamConnectorNotFoundError, PublicToolNameConflictError, DownstreamConnectorConflictError, PersonalOAuthSetupRequired) as error:
        raise present_downstream_mcp_error(error) from error
    if rejection == "unavailable":
        raise HTTPException(404, detail="Connector is not available for publication")
    if rejection == "not_configured":
        return JSONResponse(status_code=422, content={"message": "Connector configuration must be valid before publishing"})
    if rejection is not None:
        return JSONResponse(status_code=422, content=rejection.model_dump(exclude_none=True))
    return ConnectorPublicationResponse(connector_id=str(publication.connector_id), publication_status=state)


@router.post("/publish", response_model=ConnectorPublicationResponse)
async def publish_connector(publication: PublicationAccess, request: Request) -> ConnectorPublicationResponse | JSONResponse:
    return await _apply(publication, request, "published")


@router.post("/unpublish", response_model=ConnectorPublicationResponse)
async def unpublish_connector(publication: PublicationAccess, request: Request) -> ConnectorPublicationResponse | JSONResponse:
    return await _apply(publication, request, "unpublished")
