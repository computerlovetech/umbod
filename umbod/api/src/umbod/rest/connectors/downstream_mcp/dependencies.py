from umbod.infrastructure import (
    DownstreamMcpConnections,
    create_downstream_mcp_connections,
    create_downstream_mcp_discovery,
)
from umbod.core.connectors.downstream_mcp.adapters.settings import DownstreamMcpInfrastructureSettings
from umbod.core.connectors.downstream_mcp.adapters.icon_discovery import FaviconDiscoveringMcpProbe
from umbod.core.icons import FaviconDiscovery
from umbod.rest.connectors.icons import get_favicon_discovery

from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationStore
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores, create_downstream_mcp_stores
from typing import Annotated
from uuid import uuid4
from fastapi import Depends, Header, HTTPException, Request
from umbod.config import AppConfig
from umbod.core.callers import CallerContext
from umbod.core.connectors.downstream_mcp.models import RegistrationSource
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupService, PendingDownstreamSetup
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.connectors.downstream_mcp.errors import setup_conflict
from umbod.rest.connectors.downstream_mcp.setup_routes import get_downstream_setup_service
from umbod.rest.connectors.portable.setup_dependencies import parse_setup_id, require_setup_access
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.core.identity import AggregateConnectorIdentityCatalog, ConnectorIdentity
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.capabilities.tools.names import PublicToolIdentity, PublicToolIdentitySource, PublicToolNameValidator
from umbod.core.connectors.native.registry import ConnectorDefinitionFilter, ConnectorRegistry
from umbod.core.activation import (
    ActivationPort,
    ActivationStore,
    CapabilityActivationService,
    CapabilitySourceActivationCatalog,
    InMemoryActivationNotifier,
)
from umbod.core.connectors.downstream_mcp.catalog import DownstreamConnectorCatalogLifecycle, StoreBackedDownstreamCapabilityCatalog
from umbod.core.connectors.downstream_mcp.management import (
    DownstreamConnectorCreator,
    DownstreamConnectorDeleter,
    DownstreamConnectorInventoryReader,
    DownstreamConnectorPreparation,
    DownstreamConnectorQueries,
    DownstreamConnectorUpdater,
)
from umbod.core.connectors.downstream_mcp.stores import ConnectorDefinitionStore, ConnectorHealthStore, EncryptedCredentialStore, ToolCatalogStore
from umbod.core.connectors.downstream_mcp.probe import DownstreamMcpProbe
from umbod.core.connectors.downstream_mcp.publishing import DownstreamConnectorPublisher
from umbod.core.connectors.openapi.stores import OpenApiConnectorStore
from umbod.core.permissions import GroupPermissionStore
from umbod.core.connectors.downstream_mcp.adapters.settings import (
    downstream_mcp_infrastructure_settings_from_app_config,
)
from umbod.rest.connectors.dependencies import (
    get_capability_activation_store,
    get_connector_publishing_store,
)
from umbod.rest.connectors.native.dependencies import get_connector_registry
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.mcp_permissions.dependencies import get_group_permission_store
Factories = Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)]

async def get_registration_source(
    request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    service: Annotated[DownstreamSetupService, Depends(get_downstream_setup_service)],
    setup_header: Annotated[str, Header(alias="X-Umbod-Setup-Id", default_factory=str, json_schema_extra={"format": "uuid"})],
) -> RegistrationSource:
    if "X-Umbod-Setup-Id" not in request.headers:
        return "standalone"
    require_setup_access(request, config, caller)
    if len(request.headers.getlist("X-Umbod-Setup-Id")) != 1:
        raise HTTPException(422, detail={"code": "invalid_setup_id"})
    setup_id = parse_setup_id(setup_header)
    pending = await service.status_by_id(setup_id)
    if not isinstance(pending, PendingDownstreamSetup) or pending.connector_id:
        raise setup_conflict()
    return setup_id


class UuidDownstreamConnectorIdGenerator:

    def new_id(self) -> str:
        return str(uuid4())

def get_downstream_infrastructure_settings(factories: Factories) -> DownstreamMcpInfrastructureSettings:
    return downstream_mcp_infrastructure_settings_from_app_config(factories.settings)

async def get_downstream_stores(factories: Factories) -> DownstreamMcpStores:
    await factories.persistence_runtime.readiness.ensure_ready()
    ciphers = factories.connector_ciphers
    return await create_downstream_mcp_stores(
        ciphers.downstream_mcp, factories.persistence_runtime.database,
        oauth_application_encryption_available=ciphers.oauth_application_encryption_available,
    )

def get_personal_oauth_configuration_store(
    stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)],
) -> PersonalOAuthConfigurationStore:
    return stores.personal_oauth_configurations


def get_definition_store(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)]) -> ConnectorDefinitionStore:
    return stores.definitions

def get_downstream_connector_inventory_reader(
    definitions: Annotated[ConnectorDefinitionStore, Depends(get_definition_store)],
    publishing: Annotated[ConnectorPublishingStore, Depends(get_connector_publishing_store)],
    factories: Factories,
) -> DownstreamConnectorInventoryReader:
    return DownstreamConnectorInventoryReader(
        definitions, factories.persistence_runtime.database, publishing,
    )


def get_credential_store(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)]) -> EncryptedCredentialStore:
    return stores.credentials

def get_catalog_store(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)]) -> ToolCatalogStore:
    return stores.catalogs

def get_health_store(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)]) -> ConnectorHealthStore:
    return stores.health

def get_downstream_connections(settings: Annotated[DownstreamMcpInfrastructureSettings, Depends(get_downstream_infrastructure_settings)], stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)]) -> DownstreamMcpConnections:
    return create_downstream_mcp_connections(settings, stores.credentials)

def get_downstream_connector_probe(
    connections: Annotated[DownstreamMcpConnections, Depends(get_downstream_connections)],
    discovery: Annotated[FaviconDiscovery, Depends(get_favicon_discovery)],
) -> DownstreamMcpProbe:
    return FaviconDiscoveringMcpProbe(connections.connection, discovery)

def get_downstream_connector_preparation(probe: Annotated[DownstreamMcpProbe, Depends(get_downstream_connector_probe)]) -> DownstreamConnectorPreparation:
    return DownstreamConnectorPreparation(probe)

def get_downstream_connector_queries(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)], publishing: Annotated[ConnectorPublishingStore, Depends(get_connector_publishing_store)]) -> DownstreamConnectorQueries:
    return DownstreamConnectorQueries(stores.definitions, stores.credentials, stores.catalogs, stores.health, publishing)

def get_public_tool_name_validator() -> PublicToolNameValidator:
    return PublicToolNameValidator()

class RegistryPublicToolIdentitySource:

    def __init__(self, registry: ConnectorRegistry) -> None:
        self._registry = registry

    async def identities(self) -> tuple[PublicToolIdentity, ...]:
        return tuple((PublicToolIdentity(connector_id=definition.metadata.id, tool_name_prefix=definition.tool_name_prefix, operation_name=operation_name) for definition in self._registry.list_connector_definitions(ConnectorDefinitionFilter(availability='available')) for operation_name in definition.tool_descriptions))

def get_public_tool_identity_source(registry: Annotated[ConnectorRegistry, Depends(get_connector_registry)]) -> PublicToolIdentitySource:
    return RegistryPublicToolIdentitySource(registry)

def get_downstream_connector_updater(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)], publishing: Annotated[ConnectorPublishingStore, Depends(get_connector_publishing_store)], preparation: Annotated[DownstreamConnectorPreparation, Depends(get_downstream_connector_preparation)], queries: Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)], validator: Annotated[PublicToolNameValidator, Depends(get_public_tool_name_validator)], identity_source: Annotated[PublicToolIdentitySource, Depends(get_public_tool_identity_source)]) -> DownstreamConnectorUpdater:
    return DownstreamConnectorUpdater(stores.credentials, publishing, stores.unit_of_work, preparation, queries, validator, identity_source)

def get_downstream_connector_catalog_lifecycle(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)], probe: Annotated[DownstreamMcpProbe, Depends(get_downstream_connector_probe)], queries: Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)], factories: Factories, identity_source: Annotated[PublicToolIdentitySource, Depends(get_public_tool_identity_source)]) -> DownstreamConnectorCatalogLifecycle:
    discovery = create_downstream_mcp_discovery(downstream_mcp_infrastructure_settings_from_app_config(factories.settings), probe)
    return DownstreamConnectorCatalogLifecycle(discovery, stores.unit_of_work, queries, identity_source)

def get_downstream_connector_publisher(factories: Factories, stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)], publishing: Annotated[ConnectorPublishingStore, Depends(get_connector_publishing_store)], queries: Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)], identity_source: Annotated[PublicToolIdentitySource, Depends(get_public_tool_identity_source)]) -> DownstreamConnectorPublisher:
    return DownstreamConnectorPublisher(publishing, queries, stores.unit_of_work, identity_source, factories.settings.endpoints.api_base_url.rstrip("/") + "/api/oauth/downstream-mcp/callback")

def get_downstream_connector_deleter(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)], permissions: Annotated[GroupPermissionStore, Depends(get_group_permission_store)], queries: Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)]) -> DownstreamConnectorDeleter:
    return DownstreamConnectorDeleter(permissions, stores.unit_of_work, queries)

def get_downstream_tool_activation_port(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)], catalogs: Annotated[ToolCatalogStore, Depends(get_catalog_store)], activations: Annotated[ActivationStore, Depends(get_capability_activation_store)]) -> ActivationPort:
    capabilities = StoreBackedDownstreamCapabilityCatalog(stores.definitions, catalogs)
    catalog = CapabilitySourceActivationCatalog(capabilities, activations, 'downstream_mcp')
    return CapabilityActivationService(catalog, activations, InMemoryActivationNotifier())

class RegistryIdentitySource:

    def __init__(self, registry: ConnectorRegistry) -> None:
        self._registry = registry

    async def identities(self) -> tuple[ConnectorIdentity, ...]:
        return tuple((ConnectorIdentity(connector_id=item.metadata.id, connector_type='built_in') for item in self._registry.list_connector_definitions(ConnectorDefinitionFilter(availability='registered'))))

class OpenApiIdentitySource:

    def __init__(self, store: OpenApiConnectorStore) -> None:
        self._store = store

    async def identities(self) -> tuple[ConnectorIdentity, ...]:
        return tuple((ConnectorIdentity(connector_id=item.connector_id, connector_type='openapi') for item in await self._store.list_connectors()))

class DownstreamIdentitySource:

    def __init__(self, store: ConnectorDefinitionStore) -> None:
        self._store = store

    async def identities(self) -> tuple[ConnectorIdentity, ...]:
        return tuple((ConnectorIdentity(connector_id=item.connector_id, connector_type='downstream_mcp') for item in (await self._store.list()).definitions))

async def get_connector_identity_catalog(registry: Annotated[ConnectorRegistry, Depends(get_connector_registry)], factories: Factories, definitions: Annotated[ConnectorDefinitionStore, Depends(get_definition_store)]) -> AggregateConnectorIdentityCatalog:
    return AggregateConnectorIdentityCatalog((RegistryIdentitySource(registry), OpenApiIdentitySource(await factories.openapi_connector_store.create()), DownstreamIdentitySource(definitions)))

def get_downstream_connector_creator(stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)], identity_catalog: Annotated[AggregateConnectorIdentityCatalog, Depends(get_connector_identity_catalog)], preparation: Annotated[DownstreamConnectorPreparation, Depends(get_downstream_connector_preparation)]) -> DownstreamConnectorCreator:
    return DownstreamConnectorCreator(stores.definitions, UuidDownstreamConnectorIdGenerator(), identity_catalog, preparation, stores.unit_of_work)
