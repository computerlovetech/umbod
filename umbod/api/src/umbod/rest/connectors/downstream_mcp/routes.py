from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status

from umbod.core.connectors.downstream_mcp.models import RegistrationSource
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupConflict
from umbod.core.capabilities.descriptions import (
    ConnectorCapabilityDescriptionKey,
    ConnectorCapabilityDescriptionOverrideStore,
    OverriddenCapabilityDescription,
    SetCapabilityDescriptionOverride,
)
from umbod.core.identity import (
    ConnectorIdentityConflictError,
)
from umbod.core.capabilities.tools.names import PublicToolNameConflictError
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    CreatePersonalOAuthConnectorDefinition,
    uses_personal_oauth,
    ConnectorUnhealthy,
    NoAuthCreateConnectorDefinition,
    StaticBearerCreateConnectorDefinition,
    DiscoveryFailed,
    NoAuthConnectorDefinition,
    StaticBearerConnectorDefinition,
)
from umbod.core.connectors.downstream_mcp.catalog import (
    DownstreamConnectorCatalogLifecycle,
)
from umbod.core.connectors.downstream_mcp.errors import (
    DownstreamConnectorConflictError,
    DownstreamConnectorNotFoundError,
)
from umbod.core.connectors.downstream_mcp.management import (
    DownstreamConnectorCreator,
    DownstreamConnectorDeleteBlocked,
    DownstreamConnectorDeleter,
    DownstreamConnectorInventoryItem,
    DownstreamConnectorInventoryReader,
    DownstreamConnectorQueries,
    DownstreamConnectorUpdater,
)
from umbod.core.connectors.downstream_mcp.probe import (
    DownstreamConnectorValidationError,
)
from umbod.core.connectors.downstream_mcp.publishing import DownstreamConnectorPublisher
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import PersonalOAuthSetupRequired
from umbod.core.connectors.downstream_mcp.stores import (
    ConnectorHealthFound,
    ToolCatalogFound,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfiguration,
    PersonalOAuthConfigurationConflict,
    PersonalOAuthConfigurationQuery,
    PersonalOAuthConfigurationStore,
    PersonalOAuthConfigurationUnavailable,
    PersonalOAuthSettings,
    PreconfiguredConfidentialOAuthClient,
    DynamicConfidentialOAuthClient,
    PreconfiguredPublicOAuthClient,
    ReplacePersonalOAuthConfiguration,
)
from umbod.rest.connectors.downstream_mcp.personal_validation import PersonalConfigurationValidationRoute
from umbod.rest.connectors.downstream_mcp.personal_tools import router as personal_tools_router
from umbod.rest.connectors.downstream_mcp.personal_oauth_setup import router as personal_oauth_setup_router
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.connectors.schemas import (
    OverriddenInitialCapabilityDescriptionOverride,
)
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.connectors.downstream_mcp.dependencies import (
    get_personal_oauth_configuration_store,
    get_downstream_connector_catalog_lifecycle,
    get_downstream_connector_creator,
    get_registration_source,
    get_downstream_connector_deleter,
    get_downstream_connector_inventory_reader,
    get_downstream_connector_publisher,
    get_downstream_connector_queries,
    get_downstream_connector_updater,
)
from umbod.rest.connectors.downstream_mcp.errors import (
    setup_conflict,
    present_delete_blocked,
    present_discovery_failure,
    present_downstream_mcp_error,
)
from umbod.rest.connectors.downstream_mcp.schemas import (
    DynamicPublicClientResponse,
    DynamicConfidentialClientResponse,
    PersonalOAuthConfigurationResponse,
    PreconfiguredConfidentialClientResponse,
    PreconfiguredPublicClientResponse,
    ReplacePersonalOAuthConfigurationRequest,
    BearerCreateConfigurationRequest,
    CapabilityDescriptionOverrideResponse,
    OverriddenCapabilityDescriptionOverrideResponse,
    SystemCapabilityDescriptionOverrideResponse,
    ConnectorHealthResponse,
    ConnectorListResponse,
    ConnectorMetadataPatchRequest,
    ConnectorConfigurationRequest,
    ConnectorConfigurationResponse,
    ConnectorResponse,
    ConnectorSummaryResponse,
    CreateConnectorRequest,
    CreatePersonalOAuthConnectorRequest,
    PublicationResponse,
)


from .endpoint_access import router as endpoint_access_router
from .personal_oauth_metadata import router as personal_oauth_metadata_router
from .registry import router as registry_router


router = APIRouter(
    prefix="/connectors/mcp", tags=["downstream-mcp-connectors"],
    route_class=PersonalConfigurationValidationRoute,
)
router.include_router(personal_tools_router)
router.include_router(personal_oauth_setup_router)
router.include_router(personal_oauth_metadata_router)
router.include_router(registry_router)
router.include_router(endpoint_access_router)
ConfigurationStore = Annotated[
    PersonalOAuthConfigurationStore, Depends(get_personal_oauth_configuration_store)
]
Factories = Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)]
Queries = Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)]
InventoryReader = Annotated[
    DownstreamConnectorInventoryReader, Depends(get_downstream_connector_inventory_reader)
]
Creator = Annotated[DownstreamConnectorCreator, Depends(get_downstream_connector_creator)]
Updater = Annotated[DownstreamConnectorUpdater, Depends(get_downstream_connector_updater)]
CatalogLifecycle = Annotated[
    DownstreamConnectorCatalogLifecycle, Depends(get_downstream_connector_catalog_lifecycle)
]
Publisher = Annotated[DownstreamConnectorPublisher, Depends(get_downstream_connector_publisher)]
Deleter = Annotated[DownstreamConnectorDeleter, Depends(get_downstream_connector_deleter)]


def get_public_mcp_base_url(
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> str:
    return factories.settings.endpoints.mcp_base_url.rstrip("/")


async def get_capability_description_override_store(
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> ConnectorCapabilityDescriptionOverrideStore:
    return await factories.connector_capability_description_override_store.create()


PublicMcpBaseUrl = Annotated[str, Depends(get_public_mcp_base_url)]
OverrideStore = Annotated[
    ConnectorCapabilityDescriptionOverrideStore, Depends(get_capability_description_override_store)
]


def _create_definition(
    request: CreateConnectorRequest, registration_source: RegistrationSource,
) -> NoAuthCreateConnectorDefinition | StaticBearerCreateConnectorDefinition:
    metadata = request.metadata
    configuration = request.configuration
    shared = dict(
        registration_source=registration_source,
        display_name=metadata.display_name,
        tool_name_prefix=metadata.tool_name_prefix,
        capability_description=metadata.capability_description,
        endpoint_url=configuration.endpoint_url,
        public_path=metadata.public_path,
    )
    if isinstance(configuration, BearerCreateConfigurationRequest):
        return StaticBearerCreateConnectorDefinition(
            **shared,
            bearer_token=configuration.bearer_token,
            header_type=configuration.header_type,
            custom_header_name=configuration.custom_header_name,
        )
    return NoAuthCreateConnectorDefinition(**shared)


async def _response(
    queries: DownstreamConnectorQueries,
    definition: ConnectorDefinition,
    public_mcp_base_url: str,
    override_store: ConnectorCapabilityDescriptionOverrideStore,
) -> ConnectorResponse:
    key = ConnectorCapabilityDescriptionKey(
        kind="downstream_mcp", connector_id=definition.connector_id
    )
    override = await override_store.get(key)
    if isinstance(override, OverriddenCapabilityDescription):
        effective_description = override.description
        override_response: CapabilityDescriptionOverrideResponse = (
            OverriddenCapabilityDescriptionOverrideResponse(
                description=override.description,
                revision=override.revision,
            )
        )
    else:
        effective_description = definition.capability_description
        override_response = SystemCapabilityDescriptionOverrideResponse(revision=override.revision)
    health_result = await queries.health(definition.connector_id)
    if isinstance(health_result, ConnectorHealthFound):
        health = health_result.health
        health_response = ConnectorHealthResponse(
            status=health.status,
            checked_at=health.checked_at,
            reason=health.reason if isinstance(health, ConnectorUnhealthy) else None,
        )
    else:
        health_response = ConnectorHealthResponse(status="unknown")
    catalog_result = await queries.catalog(definition.connector_id)
    icon_url = (
        catalog_result.snapshot.server_icons[0].src
        if isinstance(catalog_result, ToolCatalogFound) and catalog_result.snapshot.server_icons
        else ""
    )
    return ConnectorResponse(
        connector_id=definition.connector_id,
        display_name=definition.display_name,
        tool_name_prefix=definition.tool_name_prefix,
        icon_url=icon_url,
        capability_description=effective_description,
        base_capability_description=definition.capability_description,
        effective_capability_description=effective_description,
        capability_description_override=override_response,
        endpoint_url=definition.endpoint_url,
        public_path=definition.public_path,
        public_url=f"{public_mcp_base_url}{definition.public_path}",
        auth_mode=definition.auth_type,
        authorization_mode="personal" if uses_personal_oauth(definition) else "shared",
        header_type=(
            definition.header_type
            if isinstance(definition, StaticBearerConnectorDefinition)
            else "bearer"
        ),
        custom_header_name=(
            definition.custom_header_name
            if isinstance(definition, StaticBearerConnectorDefinition)
            else None
        ),
        credential_configured=await queries.credential_configured(definition.connector_id),
        publication_status=(
            "published" if await queries.is_published(definition.connector_id) else "unpublished"
        ),
        health=health_response,
    )


def _summary_response(item: DownstreamConnectorInventoryItem) -> ConnectorSummaryResponse:
    definition = item.definition
    health_result = item.health
    if isinstance(health_result, ConnectorHealthFound):
        health = health_result.health
        health_response = ConnectorHealthResponse(
            status=health.status,
            checked_at=health.checked_at,
            reason=health.reason if isinstance(health, ConnectorUnhealthy) else None,
        )
    else:
        health_response = ConnectorHealthResponse(status="unknown")
    return ConnectorSummaryResponse(
        connector_id=definition.connector_id,
        display_name=definition.display_name,
        icon_url=item.icon_url,
        auth_mode=definition.auth_type,
        authorization_mode="personal" if uses_personal_oauth(definition) else "shared",
        publication_status="published" if item.published else "unpublished",
        health=health_response,
    )


@router.get("", response_model=ConnectorListResponse)
async def list_connectors(inventory: InventoryReader) -> ConnectorListResponse:
    return ConnectorListResponse(
        connectors=tuple(_summary_response(item) for item in await inventory.read())
    )


@router.post("", response_model=ConnectorResponse, status_code=status.HTTP_201_CREATED)
async def create_connector(
    request: CreateConnectorRequest,
    registration_source: Annotated[RegistrationSource, Depends(get_registration_source)],
    creator: Creator,
    queries: Queries,
    deleter: Deleter,
    public_mcp_base_url: PublicMcpBaseUrl,
    override_store: OverrideStore,
) -> ConnectorResponse:
    if registration_source != "standalone" and isinstance(
        request.capability_description_override, OverriddenInitialCapabilityDescriptionOverride,
    ):
        raise HTTPException(422, detail={"code": "setup_override_not_supported"})
    try:
        definition = await creator.create(_create_definition(request, registration_source))
        try:
            if isinstance(
                request.capability_description_override,
                OverriddenInitialCapabilityDescriptionOverride,
            ):
                await override_store.set(
                    SetCapabilityDescriptionOverride(
                        key=ConnectorCapabilityDescriptionKey(
                            kind="downstream_mcp", connector_id=definition.connector_id
                        ),
                        description=request.capability_description_override.description,
                        expected_revision=0,
                    )
                )
        except Exception as error:
            cleanup = await deleter.delete(definition.connector_id)
            if isinstance(cleanup, DownstreamConnectorDeleteBlocked):
                raise present_delete_blocked(cleanup) from error
            raise
        return await _response(queries, definition, public_mcp_base_url, override_store)
    except DownstreamSetupConflict:
        raise setup_conflict() from None
    except (
        ConnectorIdentityConflictError,
        DownstreamConnectorConflictError,
        DownstreamConnectorValidationError,
    ) as error:
        raise present_downstream_mcp_error(error) from error
    except ValueError as error:
        raise present_downstream_mcp_error(error) from error


@router.post(
    "/personal-oauth", response_model=ConnectorResponse, status_code=status.HTTP_201_CREATED
)
async def create_personal_oauth_connector(
    request: CreatePersonalOAuthConnectorRequest,
    registration_source: Annotated[RegistrationSource, Depends(get_registration_source)],
    creator: Creator,
    queries: Queries,
    public_mcp_base_url: PublicMcpBaseUrl,
    override_store: OverrideStore,
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> ConnectorResponse:
    _require_personal_configuration_available(factories)
    _require_confidential_encryption(request.configuration.oauth_configuration, factories)
    command = CreatePersonalOAuthConnectorDefinition(
        registration_source=registration_source,
        **request.metadata.model_dump(), endpoint_url=request.configuration.endpoint_url,
        oauth_configuration=request.configuration.oauth_configuration,
    )
    try:
        definition = await creator.create_personal_oauth(command)
    except DownstreamSetupConflict:
        raise setup_conflict() from None
    except (ConnectorIdentityConflictError, DownstreamConnectorConflictError):
        raise HTTPException(status_code=409, detail={"code": "connector_conflict"}) from None
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "invalid_personal_oauth_configuration"}) from None
    return await _response(queries, definition, public_mcp_base_url, override_store)


def _require_personal_configuration_available(factories: ConnectorApiDependencyFactories) -> None:
    if not factories.settings.personal_connections.enabled:
        raise HTTPException(status_code=404, detail={"code": "personal_connections_unavailable"})


def _require_confidential_encryption(
    settings: PersonalOAuthSettings, factories: ConnectorApiDependencyFactories,
) -> None:
    if (
        isinstance(settings.client, (PreconfiguredConfidentialOAuthClient, DynamicConfidentialOAuthClient))
        and not factories.settings.connector_security.configuration_secret.strip()
    ):
        raise HTTPException(status_code=422, detail={"code": "personal_oauth_encryption_required"})


def _personal_configuration_response(
    configuration: PersonalOAuthConfiguration,
) -> PersonalOAuthConfigurationResponse:
    client = configuration.policy.client
    if isinstance(client, PreconfiguredConfidentialOAuthClient):
        projection = PreconfiguredConfidentialClientResponse(
            kind=client.kind, issuer_url=client.issuer_url, client_id=client.client_id,
            token_endpoint_auth_method=client.token_endpoint_auth_method,
            client_secret_configured=True,
        )
    elif isinstance(client, DynamicConfidentialOAuthClient):
        projection = DynamicConfidentialClientResponse(kind=client.kind, approved_issuers=client.approved_issuers, token_endpoint_auth_method=client.token_endpoint_auth_method)
    elif isinstance(client, PreconfiguredPublicOAuthClient):
        projection = PreconfiguredPublicClientResponse(
            kind=client.kind, issuer_url=client.issuer_url, client_id=client.client_id,
        )
    else:
        projection = DynamicPublicClientResponse(kind=client.kind, approved_issuers=client.approved_issuers)
    return PersonalOAuthConfigurationResponse(
        connector_id=configuration.connector_id, revision=configuration.policy.revision,
        requested_scopes=configuration.policy.requested_scopes, client=projection,
    )


@router.get("/{connector_id}/personal-oauth", response_model=PersonalOAuthConfigurationResponse)
async def get_personal_oauth_configuration(
    connector_id: str, store: ConfigurationStore, factories: Factories,
) -> PersonalOAuthConfigurationResponse:
    _require_personal_configuration_available(factories)
    try:
        configuration = await store.get(PersonalOAuthConfigurationQuery(connector_id=connector_id))
    except PersonalOAuthConfigurationUnavailable:
        raise HTTPException(status_code=404, detail={"code": "personal_oauth_configuration_unavailable"}) from None
    return _personal_configuration_response(configuration)


@router.put("/{connector_id}/personal-oauth", response_model=PersonalOAuthConfigurationResponse)
async def replace_personal_oauth_configuration(
    connector_id: str, request: ReplacePersonalOAuthConfigurationRequest,
    store: ConfigurationStore, factories: Factories,
) -> PersonalOAuthConfigurationResponse:
    _require_personal_configuration_available(factories)
    _require_confidential_encryption(request.settings, factories)
    try:
        configuration = await store.replace(ReplacePersonalOAuthConfiguration(
            connector_id=connector_id, expected_revision=request.expected_revision,
            settings=request.settings,
        ))
    except PersonalOAuthConfigurationUnavailable:
        raise HTTPException(status_code=404, detail={"code": "personal_oauth_configuration_unavailable"}) from None
    except PersonalOAuthConfigurationConflict:
        raise HTTPException(status_code=409, detail={"code": "personal_oauth_configuration_conflict"}) from None
    return _personal_configuration_response(configuration)


@router.get("/{connector_id}", response_model=ConnectorResponse)
async def get_connector(
    connector_id: str,
    queries: Queries,
    public_mcp_base_url: PublicMcpBaseUrl,
    override_store: OverrideStore,
) -> ConnectorResponse:
    try:
        return await _response(
            queries, await queries.get(connector_id), public_mcp_base_url, override_store
        )
    except DownstreamConnectorNotFoundError as error:
        raise present_downstream_mcp_error(error) from error


def _definition_with_configuration(
    current: ConnectorDefinition, request: ConnectorConfigurationRequest
) -> ConnectorDefinition:
    values = dict(
        connector_id=current.connector_id,
        display_name=current.display_name,
        tool_name_prefix=current.tool_name_prefix,
        capability_description=current.capability_description,
        endpoint_url=request.endpoint_url,
        public_path=current.public_path,
    )
    if request.auth_mode == "static_bearer":
        return StaticBearerConnectorDefinition(
            **values,
            header_type=request.header_type,
            custom_header_name=request.custom_header_name,
        )
    return NoAuthConnectorDefinition(**values)


@router.patch("/{connector_id}", response_model=ConnectorResponse)
async def patch_connector(
    connector_id: str,
    request: ConnectorMetadataPatchRequest,
    queries: Queries,
    updater: Updater,
    public_mcp_base_url: PublicMcpBaseUrl,
    override_store: OverrideStore,
) -> ConnectorResponse:
    try:
        updated = await updater.update_metadata(connector_id, request.model_dump(exclude_unset=True))
        return await _response(queries, updated, public_mcp_base_url, override_store)
    except (
        DownstreamConnectorNotFoundError,
        DownstreamConnectorValidationError,
        ValueError,
    ) as error:
        raise present_downstream_mcp_error(error) from error


async def _configuration_response(
    connector_id: str, queries: DownstreamConnectorQueries
) -> ConnectorConfigurationResponse:
    definition = await queries.get(connector_id)
    configured = await queries.credential_configured(connector_id)
    return ConnectorConfigurationResponse(
        endpoint_url=definition.endpoint_url,
        auth_mode=definition.auth_type,
        authorization_mode="personal" if uses_personal_oauth(definition) else "shared",
        header_type=(
            definition.header_type
            if isinstance(definition, StaticBearerConnectorDefinition)
            else "bearer"
        ),
        custom_header_name=(
            definition.custom_header_name
            if isinstance(definition, StaticBearerConnectorDefinition)
            else None
        ),
        credential_configured=configured,
    )


@router.put("/{connector_id}/configuration", response_model=ConnectorConfigurationResponse)
async def put_configuration(
    connector_id: str,
    request: ConnectorConfigurationRequest,
    queries: Queries,
    updater: Updater,
) -> ConnectorConfigurationResponse:
    try:
        current = await queries.get(connector_id)
        await updater.update(
            current, _definition_with_configuration(current, request), request.bearer_token or "", setup_id="standalone"
        )
        return await _configuration_response(connector_id, queries)
    except (
        DownstreamConnectorNotFoundError,
        DownstreamConnectorValidationError,
        ValueError,
    ) as error:
        raise present_downstream_mcp_error(error) from error


@router.delete("/{connector_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connector(
    connector_id: str, deleter: Deleter, override_store: OverrideStore
) -> Response:
    try:
        result = await deleter.delete(connector_id)
        if isinstance(result, DownstreamConnectorDeleteBlocked):
            raise present_delete_blocked(result)
        await override_store.delete(
            ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id=connector_id)
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except DownstreamConnectorNotFoundError as error:
        await override_store.delete(
            ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id=connector_id)
        )
        raise present_downstream_mcp_error(error) from error


@router.post("/{connector_id}/discoveries", response_model=ConnectorResponse)
async def refresh_discovery(
    connector_id: str,
    queries: Queries,
    lifecycle: CatalogLifecycle,
    public_mcp_base_url: PublicMcpBaseUrl,
    override_store: OverrideStore,
) -> ConnectorResponse:
    try:
        result = await lifecycle.refresh(connector_id)
        if isinstance(result, DiscoveryFailed):
            raise present_discovery_failure(connector_id)
        return await _response(
            queries, await queries.get(connector_id), public_mcp_base_url, override_store
        )
    except DownstreamConnectorNotFoundError as error:
        raise present_downstream_mcp_error(error) from error
    except ValueError as error:
        raise present_downstream_mcp_error(error) from error


@router.put("/{connector_id}/publication", response_model=PublicationResponse)
async def publish_connector(connector_id: str, publisher: Publisher) -> PublicationResponse:
    try:
        await publisher.publish(connector_id)
    except (PublicToolNameConflictError, DownstreamConnectorConflictError, PersonalOAuthSetupRequired) as error:
        raise present_downstream_mcp_error(error) from error
    return PublicationResponse(connector_id=connector_id, publication_status="published")


@router.delete("/{connector_id}/publication", response_model=PublicationResponse)
async def unpublish_connector(connector_id: str, publisher: Publisher) -> PublicationResponse:
    await publisher.unpublish(connector_id)
    return PublicationResponse(connector_id=connector_id, publication_status="unpublished")
