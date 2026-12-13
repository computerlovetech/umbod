from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial
from secrets import token_urlsafe
from time import time
from uuid import UUID

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token

from umbod.config.identity_policy import filesystem_managed_issuer, local_development_identity_enabled
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER
from umbod.core.administrator import (
    AdministratorAccess,
    AdministratorChanges,
    AdministratorDiscovery,
    AdministratorInspection,
)
from umbod.core.administrator.connector_configuration import AdministratorConnectorConfigurationService
from umbod.core.administrator.connector_configuration.mutation import CatalogAdministratorConfigurationMutation
from umbod.core.administrator.connector_configuration.reader import CatalogAdministratorConnectorConfigurationReader
from umbod.core.administrator.connector_inventory import CatalogConnectorInventory
from umbod.core.administrator.group_grants import DatabaseAdministratorGrantReader
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.configuration import (
    ConnectorConfigurationService,
    ConnectorCurrentConfigurationStore,
)
from umbod.core.configuration.persistence import TextCipher
from umbod.core.configuration.persistence.factories import create_encrypted_connector_configuration_store
from umbod.core.connectors.downstream_mcp.catalog import StoreBackedDownstreamCapabilityCatalog
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupService
from umbod.core.connectors.downstream_mcp.stores import create_downstream_mcp_stores
from umbod.core.connectors.native.capabilities import NativeCapabilityCatalog
from umbod.core.connectors.native.configuration_adapter import ConnectorConfigurationSchemaRegistryAdapter
from umbod.core.connectors.native.registry import ConnectorRegistry, InMemoryConnectorRegistry
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.connectors.openapi.catalog import StoreBackedOpenApiCapabilityCatalog
from umbod.core.connectors.openapi.stores.factories import ConfiguredOpenApiConnectorStoreFactory
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation
from umbod.core.connectors.portable.draft_validation.ports import DraftSourceValidator
from umbod.core.connectors.portable.drafts import DatabaseDraftStore, PortableConnectorDrafts
from umbod.core.connectors.portable.managed.administration import ManagedPortableAdministration
from umbod.core.connectors.portable.managed.exposure import PORTABLE_SHARED_TOOL_EXPOSURE_MODES
from umbod.core.connectors.portable.managed.factory import create_managed_portable_administration
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.setup import HttpSetupService, utc_now
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace,
    DeleteSharedNamespace,
    NamespaceDeletionResult,
    NamespaceManagement,
    NamespaceWriteResult,
    SaveSharedNamespace,
    SaveSharedNamespaceDescription,
    SharedNamespaceView,
)
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.mcp_registry import RegistryPage, RegistrySearch, RegistryUnavailable
from umbod.core.invocation import DatabaseApprovalNonceStore, DatabaseConnectorInvocationPolicyStore
from umbod.core.permissions import GroupPermissionManagementService, NoopPermissionChangeNotifier
from umbod.core.permissions.composition import (
    compose_connector_permission_catalog,
    compose_native_permission_catalog,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.signals import SignalPublisher
from umbod.core.system_settings import create_system_settings_service_with_defaults
from umbod.infrastructure import (
    create_filesystem_namespace_management, open_official_mcp_registry, open_portable_draft_validator,
)
from umbod.portable_runtime import open_admin_portable_runtime
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.elicitation import McpConfirmation
from umbod.mcp.portable_draft_contracts import STANDARD_SUBMISSION
from umbod.mcp.portable_drafts import PortableDraftAccess, PortableDraftValidationRuntime, register_portable_drafts
from umbod.mcp.connector_setup import register_connector_setup
from umbod.mcp.connector_setup_operations import ConnectorSetupOperations
from umbod.mcp.portable_setup_submission import local_submission_presentation
from umbod.mcp.settings import MCPAppSettings
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools import McpObservedToolRegistrar

from .authorization import current_administrator_is_authorized
from .connector_configuration.catalog import AdministratorConfigurationCatalog
from .group_operations import AdministratorGroupOperations
from .operation_facade import AdministratorOperationFacade
from .portable import PortableOperations
from .operation_registration import register_administrator_operation_tools


class _PublicMcpRegistry:
    async def search(self, query: RegistrySearch) -> RegistryPage | RegistryUnavailable:
        async with open_official_mcp_registry() as registry:
            return await registry.search(query)


class _DeferredNamespaceManagement:
    def __init__(self, create_management: Callable[[], NamespaceManagement]) -> None:
        self._create_management = create_management

    async def list(self) -> list[SharedNamespaceView]:
        return await self._create_management().list()

    async def create(self, command: CreateSharedNamespace) -> NamespaceWriteResult:
        return await self._create_management().create(command)

    async def save(
        self, namespace_id: UUID, command: SaveSharedNamespace | SaveSharedNamespaceDescription
    ) -> NamespaceWriteResult:
        return await self._create_management().save(namespace_id, command)

    async def delete(self, namespace_id: UUID, command: DeleteSharedNamespace) -> NamespaceDeletionResult:
        return await self._create_management().delete(namespace_id, command)


async def _native_configuration_store(
    runtime: ConnectorRuntime, registry: ConnectorRegistry, cipher: TextCipher, database: Database,
) -> ConnectorCurrentConfigurationStore:
    if runtime.connector_configuration_store is not None:
        return runtime.connector_configuration_store
    return ConnectorConfigurationService(
        registry=ConnectorConfigurationSchemaRegistryAdapter(registry),
        store=await create_encrypted_connector_configuration_store(database),
        cipher=cipher,
    )


_VALIDATION_CONCURRENCY = 1
_VALIDATION_DEADLINE_SECONDS = 8.0


def _build_portable_draft_validation(database: Database, validator: DraftSourceValidator) -> PortableDraftValidation:
    return PortableDraftValidation(
        PortableConnectorDrafts(DatabaseDraftStore(database)),
        validator,
        max_concurrent_validations=_VALIDATION_CONCURRENCY,
    )


def _draft_administrator_is_authorized(settings: MCPAppSettings) -> bool:
    if settings.mcp.packaged_local_mode:
        token = get_access_token()
        if token is None or token.token == settings.mcp.test_bearer_token:
            return False
    return current_administrator_is_authorized(
        settings.admin_authentication.membership_claim,
        settings.admin_authentication.required_membership,
    )


def _local_setup_enabled(settings: MCPAppSettings, server: FastMCP) -> bool:
    return (
        settings.mcp.packaged_local_mode and settings.mcp_administrator.hosting == "shared"
        and local_development_identity_enabled(settings) and settings.mcp.auth_mode == "single_test_user"
        and type(server.auth) is SingleTestUserOAuthProvider
    )


def _local_setup_administrator_is_authorized(settings: MCPAppSettings, server: FastMCP) -> bool:
    if not _local_setup_enabled(settings, server):
        return False
    token = get_access_token()
    auth = settings.admin_authentication
    return (
        auth.simulated_admin and token is not None
        and token.claims.get("iss") == LOCAL_DEVELOPMENT_ISSUER
        and token.claims.get("sub") == auth.simulated_user_id
        and _draft_administrator_is_authorized(settings)
    )


async def register_configured_administrator_tools(
    server: FastMCP,
    publisher: McpInvocationPublisher,
    settings: MCPAppSettings,
    runtime: ConnectorRuntime,
    persistence_runtime: PersistenceRuntime,
    *,
    ciphers: ConnectorCiphers,
    application_failures: SignalPublisher[ApplicationFailure],
) -> PortableDraftValidationRuntime | None:
    if not settings.feature_toggles.mcp_administrator_enabled:
        return None
    registrar = McpObservedToolRegistrar(server, publisher)
    await _register_administrator_operations(registrar, settings, runtime, persistence_runtime, ciphers=ciphers)
    if server.auth is None:
        return None
    database = persistence_runtime.database
    draft_validation = PortableDraftValidationRuntime(
        open_validator=partial(
            open_portable_draft_validator,
            max_processes=_VALIDATION_CONCURRENCY,
            deadline_seconds=_VALIDATION_DEADLINE_SECONDS,
        ),
        build_validation=partial(_build_portable_draft_validation, database),
        application_failures=application_failures,
    )
    draft_settings = partial(create_system_settings_service_with_defaults, database, defaults=ConfiguredSystemSettingsDefaults(settings))
    submission_presentation = STANDARD_SUBMISSION
    if _local_setup_enabled(settings, server):
        http_store = DatabasePortableHttpAuthenticationStore(
            database, ciphers.portable_http, bearer_encryption_available=ciphers.bearer_encryption_available,
        )
        setup_access = PortableDraftAccess(
            server, draft_settings, partial(_local_setup_administrator_is_authorized, settings, server),
            allow_local_development=True, application_failures=application_failures,
        )
        http_setup = HttpSetupService(database, http_store, clock=utc_now)
        setup = ConnectorSetupOperations(
            portable=http_setup, downstream=DownstreamSetupService(database, clock=utc_now), portable_access=setup_access.check_access,
        )
        register_connector_setup(
            server, registrar, setup_access, setup.prepare, setup.status, settings.endpoints.site_base_url,
        )
        submission_presentation = local_submission_presentation(database, http_store)
    register_portable_drafts(
        server, registrar, database, draft_settings, draft_validation,
        partial(_draft_administrator_is_authorized, settings),
        allow_local_development=local_development_identity_enabled(settings),
        application_failures=application_failures, submission_presentation=submission_presentation,
    )
    return draft_validation


async def _register_administrator_operations(
    registrar: McpObservedToolRegistrar,
    settings: MCPAppSettings,
    runtime: ConnectorRuntime,
    persistence_runtime: PersistenceRuntime,
    *,
    ciphers: ConnectorCiphers,
) -> None:
    database = persistence_runtime.database
    group_permissions = await create_group_permission_store(database)
    openapi = await ConfiguredOpenApiConnectorStoreFactory(database).create()
    downstream = await create_downstream_mcp_stores(
        ciphers.downstream_mcp, database,
        oauth_application_encryption_available=ciphers.oauth_application_encryption_available,
    )
    native = InMemoryConnectorRegistry(
        runtime.connector_registrations,
        [str(registration['id']) for registration in runtime.connector_registrations],
    )
    activations = await create_capability_activation_store(database)
    publishing = runtime.connector_publishing_store
    if publishing is None:
        publishing = await create_connector_publishing_store(database)
    native_permissions = compose_native_permission_catalog(
        NativeCapabilityCatalog.from_registry(native), native,
        await _native_configuration_store(runtime, native, ciphers.configuration, database),
        publishing, activations,
    )
    portable_catalog = DatabaseManagedConnectorCatalogStore(database)

    @asynccontextmanager
    async def portable_administration() -> AsyncIterator[ManagedPortableAdministration]:
        async with open_admin_portable_runtime() as preparation:
            yield await create_managed_portable_administration(
                database, preparation,
                DatabasePortableHttpAuthenticationStore(
                    database, ciphers.portable_http, bearer_encryption_available=ciphers.bearer_encryption_available,
                ),
                supported_deployment=settings.mcp.connector_tool_exposure_mode in PORTABLE_SHARED_TOOL_EXPOSURE_MODES
                and settings.mcp.auth_mode != "none",
            )

    permission_targets = compose_connector_permission_catalog(
        native_permissions,
        StoreBackedOpenApiCapabilityCatalog(openapi),
        StoreBackedDownstreamCapabilityCatalog(downstream.definitions, downstream.catalogs),
        downstream.definitions, publishing, activations,
        portable_catalog,
    )
    permissions = GroupPermissionManagementService(
        group_permissions, permission_targets, NoopPermissionChangeNotifier(),
    )
    catalog = AdministratorConfigurationCatalog(
        lambda: native, openapi, downstream.definitions, downstream.catalogs,
    )
    descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    reader = CatalogAdministratorConnectorConfigurationReader(
        catalog, activations, DatabaseConnectorInvocationPolicyStore(database),
        descriptions, group_permissions,
    )
    configuration = AdministratorConnectorConfigurationService(
        reader, CatalogAdministratorConfigurationMutation(
            database, catalog, reader, descriptions, group_permissions,
        ),
    )
    namespaces = _DeferredNamespaceManagement(partial(
        create_filesystem_namespace_management,
        database=database,
        issuer=filesystem_managed_issuer(settings),
    ))
    membership_claim = settings.admin_authentication.membership_claim
    required_membership = settings.admin_authentication.required_membership
    access = AdministratorAccess(required_membership)
    groups = create_group_management(database)
    facade = AdministratorOperationFacade(
        AdministratorDiscovery(
            access, CatalogConnectorInventory(native, openapi, downstream.definitions, publishing, portable_catalog),
            groups, permission_targets,
            DatabaseIdentityDirectory(database), namespaces, registry=_PublicMcpRegistry(),
            issuer=settings.oidc.issuer_url,
            permission_group_claim=settings.mcp.permission_group_claim,
        ),
        AdministratorInspection(access, configuration, DatabaseAdministratorGrantReader(database)),
        AdministratorChanges(access, configuration, permissions, namespaces),
        AdministratorGroupOperations(
            access, groups,
            McpConfirmation(DatabaseApprovalNonceStore(database), time, partial(token_urlsafe, 24)),
            membership_claim,
        ),
        membership_claim,
        PortableOperations(access, database, portable_administration),
    )
    register_administrator_operation_tools(registrar, facade, membership_claim, required_membership)
