from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status

from umbod.core.connectors.downstream_mcp.models import RegistrationSource
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupConflict
from umbod.core.capabilities.descriptions import (
    ConnectorCapabilityDescriptionKey,
    ConnectorCapabilityDescriptionOverrideStore,
    SetCapabilityDescriptionOverride,
)
from umbod.core.identity import (
    ConnectorIdentityConflictError,
)
from umbod.core.connectors.downstream_mcp.models import (
    CreatePersonalOAuthConnectorDefinition,
    NoAuthCreateConnectorDefinition,
    StaticBearerCreateConnectorDefinition,
    DiscoveryFailed,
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
    DownstreamConnectorQueries,
    DownstreamConnectorUpdater,
)
from umbod.core.connectors.downstream_mcp.probe import (
    DownstreamConnectorValidationError,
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
from umbod.rest.connectors.dependencies import get_connector_capability_description_override_store
from umbod.rest.connectors.downstream_mcp.dependencies import (
    get_public_mcp_base_url,
    get_personal_oauth_configuration_store,
    get_downstream_connector_catalog_lifecycle,
    get_downstream_connector_creator,
    get_registration_source,
    get_downstream_connector_deleter,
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
    ConnectorMetadataPatchRequest,
    ConnectorResponse,
    CreateConnectorRequest,
    CreatePersonalOAuthConnectorRequest,
)


from .endpoint_access import router as endpoint_access_router
from .personal_oauth_metadata import router as personal_oauth_metadata_router
from .registry import router as registry_router
from .presentation import connector_response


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
Creator = Annotated[DownstreamConnectorCreator, Depends(get_downstream_connector_creator)]
Updater = Annotated[DownstreamConnectorUpdater, Depends(get_downstream_connector_updater)]
CatalogLifecycle = Annotated[
    DownstreamConnectorCatalogLifecycle, Depends(get_downstream_connector_catalog_lifecycle)
]
Deleter = Annotated[DownstreamConnectorDeleter, Depends(get_downstream_connector_deleter)]


PublicMcpBaseUrl = Annotated[str, Depends(get_public_mcp_base_url)]
OverrideStore = Annotated[
    ConnectorCapabilityDescriptionOverrideStore, Depends(get_connector_capability_description_override_store)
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
        return await connector_response(queries, definition, public_mcp_base_url, override_store)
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
    return await connector_response(queries, definition, public_mcp_base_url, override_store)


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
        return await connector_response(queries, updated, public_mcp_base_url, override_store)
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
        return await connector_response(
            queries, await queries.get(connector_id), public_mcp_base_url, override_store
        )
    except DownstreamConnectorNotFoundError as error:
        raise present_downstream_mcp_error(error) from error
    except ValueError as error:
        raise present_downstream_mcp_error(error) from error
