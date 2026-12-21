from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from secrets import token_urlsafe
from time import time
from uuid import UUID

from fastmcp import FastMCP

from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.callers import CallerContext
from umbod.core.administrator import (
    AdministratorAccess,
    AdministratorChanges,
    AdministratorDiscovery,
    AdministratorInspection,
    AdministratorGrantChanges,
)
from umbod.core.administrator.capabilities import CapabilityManagement
from umbod.core.administrator.capability_catalog import CapabilityCatalog
from umbod.core.administrator.connector_configuration import AdministratorConnectorConfigurationService
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.mutation import CatalogAdministratorConfigurationMutation
from umbod.core.administrator.connector_configuration.reader import CatalogAdministratorConnectorConfigurationReader
from umbod.core.administrator.connector_deletion import ConnectorDeletion
from umbod.core.administrator.human_interaction import HumanInteractionService
from umbod.core.administrator.connector_inventory import CatalogConnectorInventory
from umbod.core.administrator.grant_policy_changes import AdministratorGrantPolicyChanges, GroupGrantOperations
from umbod.core.administrator.group_grants import DatabaseAdministratorGrantReader, ResourceAdministratorGrantWriter
from umbod.core.administrator.publication import NativeConnectorPublisher
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.configuration import (
    ConnectorConfigurationService,
    ConnectorCurrentConfigurationStore,
)
from umbod.core.configuration.persistence import TextCipher
from umbod.core.configuration.persistence.factories import create_encrypted_connector_configuration_store
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.factory import configured_personal_oauth_metadata_provider
from umbod.core.connectors.downstream_mcp.adapters.settings import DownstreamMcpInfrastructureSettings
from umbod.core.connectors.downstream_mcp.catalog import DownstreamConnectorCatalogLifecycle, StoreBackedDownstreamCapabilityCatalog
from umbod.core.connectors.downstream_mcp.endpoint_access import McpEndpointAccessCheck
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorQueries
from umbod.core.connectors.downstream_mcp.personal.oauth.administration import PersonalOAuthAdministration
from umbod.core.connectors.downstream_mcp.publishing import DownstreamConnectorPublisher
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupService
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores, create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.personal.config import PersonalConnectionsConfig
from umbod.core.connectors.native.capabilities import NativeCapabilityCatalog, RegistryPublicToolIdentitySource
from umbod.core.connectors.native.configuration_adapter import ConnectorConfigurationSchemaRegistryAdapter
from umbod.core.connectors.native.registry import ConnectorRegistry, InMemoryConnectorRegistry
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.connectors.native.setup import NativeSetupService
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionReader, ToolCatalogStore
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation
from umbod.core.connectors.portable.draft_validation.ports import DraftSourceValidator
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor, DatabaseDraftStore, PortableConnectorDrafts
from umbod.core.connectors.portable.managed.administration import ManagedPortableAdministration
from umbod.core.connectors.portable.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.portable.managed.catalog import PortableConnectorCatalog
from umbod.core.connectors.portable.managed.factory import create_managed_portable_administration
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.binding_management import BindingManagement
from umbod.core.connectors.portable.managed.http_binding_management import http_binding_management
from umbod.core.connectors.portable.managed.inventory_registry import MANAGED_TARGETS
from umbod.core.connectors.portable.managed.pinned_source import find_pinned_targets
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.setup import create_portable_setup, utc_now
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
from umbod.core.identity_directory import ObservedGroupSearchService
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.mcp_registry import RegistryPage, RegistrySearch, RegistryUnavailable
from umbod.core.invocation import DatabaseApprovalNonceStore, DatabaseConnectorInvocationPolicyStore
from umbod.core.permissions import GroupPermissionManagementService, NoopPermissionChangeNotifier
from umbod.core.permissions.composition import (
    compose_connector_permission_catalog,
    compose_native_permission_catalog,
    direct_only_connectors,
)
from umbod.core.permissions.factories import create_existing_group_permission_patcher, create_group_permission_store
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.signals import SignalPublisher
from umbod.core.skills.deletion import SkillSourceDeletion
from umbod.core.skills.grant_catalogue_store import DatabaseSkillGrantCatalogueReader
from umbod.core.skills.setup import SkillSourceSetup
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.diagnostics.oauth import PublishingOAuthFailureObserver
from umbod.infrastructure import (
    SetupProviderFactory, create_personal_oauth_administration, oauth_correlation,
    create_downstream_mcp_discovery, create_downstream_mcp_probe, create_filesystem_namespace_management,
    create_namespace_group_access_patcher, open_anonymous_mcp_initialization,
    open_official_mcp_registry, open_portable_draft_validator,
)
from umbod.portable_runtime import create_portable_http_store, open_admin_portable_runtime
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.mcp.elicitation import McpConfirmation
from umbod.mcp.portable_drafts import PortableDraftAccess, PortableDraftSettings, PortableDraftValidationRuntime, register_portable_drafts
from umbod.mcp.connector_setup import ConnectorSetup
from umbod.mcp.connector_setup_inspection import ConnectorSetupInspector
from umbod.mcp.connector_setup_operations import ConnectorSetupOperations
from umbod.mcp.portable_setup_submission import submission_presentation
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools import McpObservedToolRegistrar, McpToolRegistry

from .authorization import current_administrator_is_authorized
from .confirmation import AdministratorConfirmation
from .connector_configuration.catalog import AdministratorConfigurationCatalog
from .downstream import DownstreamOperations
from .grants import AdministratorGrantOperations
from .group_operations import AdministratorGroupOperations
from .review_delivery import ReviewDelivery
from umbod.core.administrator.deletion_reviews import create_deletion_reviews
from .namespace_deletion import AdministratorNamespaceDeletion
from umbod.core.tool_exposure import BuiltinProvider, ExposureDefaults, ExposureMode
from umbod.core.system_settings.provider_exposure import ExposureStore, InternalExposureSettings
from umbod.core.system_settings.provider_group_mappings import create_provider_group_mappings_service
from .internal_exposure import InternalExposureOperations
from .provider_group_mappings import AdministratorProviderGroupMappings
from .operation_facade import AdministratorOperationFacade
from .services import AdministratorServices, ConnectorDeletionServices, ListGitHubAppConnections
from .skill_sources import OpenSkillReader, SkillSourceOperations
from .portable import PortableOperations
from .revisions import RevisionOperations
from umbod.core.connectors.portable.managed.http_revision_store import revision_targets
from umbod.core.connectors.portable.managed.revision_application_store import DatabaseRevisionApplicationStore, DatabaseRevisionReviewStore
from .personal_oauth import PresentedOAuth, present_oauth
from .personal_oauth_operations import PersonalOAuthOperations
from .personal_tools import PersonalToolOperations
from .publication import ConnectorPublishers, PublicationOperations
from .operation_registration import register_administrator_operation_tools
from .setup_actions import register_setup_actions
from .setup_app import register_setup_app
from .setup_tools import ConnectorAuthoringVisibility


@dataclass(frozen=True)
class AdministratorIdentityPolicy:
    membership_claim: str
    required_membership: str
    directory_issuer: str
    permission_group_claim: str
    filesystem_issuer: str
    resolve_author: Callable[[CallerContext], AdministratorDraftAuthor]


@asynccontextmanager
async def _open_endpoint_check(require_public_ip: bool) -> AsyncIterator[McpEndpointAccessCheck]:
    async with (
        open_anonymous_mcp_initialization(require_public_ip=require_public_ip) as initialization,
        configured_personal_oauth_metadata_provider(require_public_ip=require_public_ip) as metadata,
    ):
        yield McpEndpointAccessCheck(initialization, metadata)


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


async def register_administrator_tools(
    server: FastMCP,
    publisher: McpInvocationPublisher,
    runtime: ConnectorRuntime,
    database: Database,
    *,
    identity: AdministratorIdentityPolicy,
    tool_exposure_default_mode: ExposureMode,
    list_github_app_connections: ListGitHubAppConnections,
    open_skill_reader: OpenSkillReader,
    workspace_origin: str,
    create_delivery: Callable[[Callable[[], AdministratorDraftAuthor]], ReviewDelivery],
    personal_oauth_redirect_uri: str,
    personal_connections: PersonalConnectionsConfig,
    setup_provider: SetupProviderFactory,
    downstream_settings: DownstreamMcpInfrastructureSettings,
    require_public_ip: bool,
    draft_settings: Callable[[], PortableDraftSettings],
    portable_execution_available: Callable[[], bool],
    ciphers: ConnectorCiphers,
    application_failures: SignalPublisher[ApplicationFailure],
) -> PortableDraftValidationRuntime:
    registrar = McpToolRegistry(server).observed(publisher)
    downstream = await create_downstream_mcp_stores(
        ciphers.downstream_mcp, database,
        oauth_application_encryption_available=ciphers.oauth_application_encryption_available,
    )
    native = InMemoryConnectorRegistry(
        runtime.connector_registrations,
        [str(registration['id']) for registration in runtime.connector_registrations],
    )
    draft_validation = PortableDraftValidationRuntime(
        open_validator=partial(
            open_portable_draft_validator,
            max_processes=_VALIDATION_CONCURRENCY,
            deadline_seconds=_VALIDATION_DEADLINE_SECONDS,
        ),
        build_validation=partial(_build_portable_draft_validation, database),
        application_failures=application_failures,
    )
    administrator_authorized = partial(current_administrator_is_authorized, identity.membership_claim, identity.required_membership)
    access = PortableDraftAccess(
        server, draft_settings, administrator_authorized,
        resolve_author=identity.resolve_author, application_failures=application_failures,
    )
    delivery = create_delivery(access.require_author)
    interactions = HumanInteractionService()
    http_store = create_portable_http_store(database, ciphers)
    native_setup = NativeSetupService(database, native, credential_encryption_available=ciphers.bearer_encryption_available, clock=utc_now)

    @asynccontextmanager
    async def portable_administration() -> AsyncIterator[ManagedPortableAdministration]:
        async with open_admin_portable_runtime() as preparation:
            yield await create_managed_portable_administration(
                database, preparation,
                http_store,
                supported_deployment=portable_execution_available(),
            )

    portable_setup = create_portable_setup(database, http_store, clock=utc_now)
    setup = ConnectorSetupOperations(
        native=native_setup,
        portable=portable_setup,
        downstream=DownstreamSetupService(database, clock=utc_now, cipher=ciphers.downstream_mcp),
        portable_access=access.check_access,
    )

    def oauth_workflow() -> PersonalOAuthAdministration[PresentedOAuth]:
        return create_personal_oauth_administration(
            store=downstream.personal_oauth_setup,
            enabled=personal_connections.enabled and personal_connections.oauth_enabled,
            redirect_uri=personal_oauth_redirect_uri, provider=setup_provider,
            failures=PublishingOAuthFailureObserver(application_failures, oauth_correlation(), operation="validate_setup"),
            present=present_oauth,
        )

    inspector = ConnectorSetupInspector(database, native_setup)
    personal_oauth = PersonalOAuthOperations(personal_connections, oauth_workflow)
    await _register_administrator_operations(
        registrar.for_provider(BuiltinProvider.ADMINISTRATOR), identity, runtime, database, native=native, downstream=downstream, ciphers=ciphers,
        personal_connections=personal_connections, open_skill_reader=open_skill_reader, list_github_app_connections=list_github_app_connections,
        downstream_settings=downstream_settings, require_public_ip=require_public_ip,
        personal_oauth_redirect_uri=personal_oauth_redirect_uri,
        tool_exposure_default_mode=tool_exposure_default_mode,
        setup=ConnectorSetup(
            access, inspector, setup, workspace_origin, personal_oauth, delivery, interactions, require_public_ip,
        ),
        delivery=delivery, interactions=interactions,
        portable_administration=portable_administration,
        authors=access, validation=draft_validation, http_store=http_store,
    )
    review_access = register_setup_app(server, access, delivery, administrator_authorized)
    register_setup_actions(registrar, access, portable_setup, portable_administration)
    register_portable_drafts(
        server, registrar.for_provider(BuiltinProvider.PORTABLE_AUTHORING), database, access, draft_validation,
        submission_presentation=submission_presentation(database),
    )
    server.add_middleware(ConnectorAuthoringVisibility(access, review_access))
    return draft_validation


async def _register_administrator_operations(
    registrar: McpObservedToolRegistrar,
    identity: AdministratorIdentityPolicy,
    runtime: ConnectorRuntime,
    database: Database,
    *,
    ciphers: ConnectorCiphers,
    native: ConnectorRegistry,
    tool_exposure_default_mode: ExposureMode,
    list_github_app_connections: ListGitHubAppConnections,
    open_skill_reader: OpenSkillReader,
    downstream: DownstreamMcpStores,
    downstream_settings: DownstreamMcpInfrastructureSettings,
    require_public_ip: bool,
    setup: ConnectorSetup,
    delivery: ReviewDelivery,
    interactions: HumanInteractionService,
    authors: PortableDraftAccess,
    validation: PortableDraftValidationRuntime,
    http_store: DatabasePortableHttpAuthenticationStore,
    personal_oauth_redirect_uri: str,
    personal_connections: PersonalConnectionsConfig,
    portable_administration: Callable[[], AbstractAsyncContextManager[ManagedPortableAdministration]],
) -> None:
    group_permissions = await create_group_permission_store(database)
    activations = await create_capability_activation_store(database)
    publishing = runtime.connector_publishing_store
    if publishing is None:
        publishing = await create_connector_publishing_store(database)
    configurations = await _native_configuration_store(runtime, native, ciphers.configuration, database)
    native_permissions = compose_native_permission_catalog(
        NativeCapabilityCatalog.from_registry(native), native, configurations, publishing, activations,
    )
    portable_catalog = DatabaseManagedConnectorCatalogStore(database)

    permission_targets = compose_connector_permission_catalog(
        native_permissions,
        StoreBackedDownstreamCapabilityCatalog(downstream.definitions, downstream.catalogs),
        downstream.definitions, publishing, activations,
        portable_catalog,
    )
    permissions = GroupPermissionManagementService(
        group_permissions, permission_targets, NoopPermissionChangeNotifier(),
    )
    catalog = AdministratorConfigurationCatalog(
        lambda: native, downstream.definitions, downstream.catalogs,
    )
    descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    defaults = ExposureDefaults(tool_exposure_default_mode, direct_only_connectors(native))
    exposure = ExposureStore(database, defaults)
    policies = DatabaseConnectorInvocationPolicyStore(database)

    async def downstream_catalog() -> tuple[ConnectorDefinitionReader, ToolCatalogStore]:
        return downstream.definitions, downstream.catalogs

    capability_catalog = CapabilityCatalog(
        native=lambda: native, downstream=downstream_catalog, portable=PortableConnectorCatalog(portable_catalog),
        portable_description=DatabaseManagedCapabilityDescriptionReader(database).read,
        activations=activations, policies=policies,
    )

    def capability_management(administration: ManagedPortableAdministration) -> CapabilityManagement:
        async def portable() -> ManagedPortableAdministration:
            return administration

        return CapabilityManagement(
            capability_catalog, descriptions, CapabilityMutation(database, descriptions, defaults), publishing, portable, exposure,
        )

    reader = CatalogAdministratorConnectorConfigurationReader(
        catalog, activations, policies,
        descriptions, group_permissions, exposure,
    )
    configuration = AdministratorConnectorConfigurationService(
        reader, CatalogAdministratorConfigurationMutation(
            database, catalog, reader, descriptions, group_permissions, defaults,
        ),
    )
    namespaces = _DeferredNamespaceManagement(partial(
        create_filesystem_namespace_management,
        database=database,
        issuer=identity.filesystem_issuer,
    ))
    access = AdministratorAccess(identity.required_membership)
    groups = create_group_management(database)
    confirmation = McpConfirmation(DatabaseApprovalNonceStore(database), time, partial(token_urlsafe, 24))
    identities = RegistryPublicToolIdentitySource(native)
    queries = DownstreamConnectorQueries(
        downstream.definitions, downstream.credentials, downstream.catalogs, downstream.health, publishing,
    )
    publishers = ConnectorPublishers(
        native=NativeConnectorPublisher(native, configurations, publishing),
        downstream=DownstreamConnectorPublisher(
            publishing, queries, downstream.unit_of_work, identities, personal_oauth_redirect_uri,
        ),
    )
    revisions = DatabaseRevisionReviewStore(database, revision_targets(http_store))
    administrator_confirmation = AdministratorConfirmation(access, confirmation, identity.membership_claim)
    grant_reader = DatabaseAdministratorGrantReader(database)
    grants = AdministratorGrantOperations(
        access,
        grant_reader,
        GroupGrantOperations(
            AdministratorGrantChanges(access, ResourceAdministratorGrantWriter(DatabaseSkillGrantService(database))),
            AdministratorGrantPolicyChanges(
                access,
                create_existing_group_permission_patcher(
                    database, permission_targets, NoopPermissionChangeNotifier(), defaults.direct_only,
                ),
                create_namespace_group_access_patcher(database=database, issuer=identity.filesystem_issuer),
            ),
        ),
    )
    directory = DatabaseIdentityDirectory(database)
    services = AdministratorServices(
        AdministratorDiscovery(
            access, CatalogConnectorInventory(native, downstream.definitions, publishing, portable_catalog),
            groups, permission_targets,
            directory, namespaces, registry=_PublicMcpRegistry(),
            skills=DatabaseSkillGrantCatalogueReader(database),
            issuer=identity.directory_issuer,
            permission_group_claim=identity.permission_group_claim,
        ),
        AdministratorInspection(access, configuration, grant_reader),
        AdministratorChanges(access, configuration, permissions, namespaces),
        AdministratorGroupOperations(access, groups, administrator_confirmation),
        identity.membership_claim,
        PortableOperations(
            access, portable_administration, capability_management,
            RevisionOperations(
                access, authors, PortableConnectorDrafts(DatabaseDraftStore(database)), validation, revisions, revisions,
                DatabaseRevisionApplicationStore(database, revision_targets(http_store)), open_admin_portable_runtime, setup.workspace_origin,
            ),
        ),
        PersonalToolOperations(
            access, personal_connections, downstream.personal_tool_administration, identities,
        ),
        InternalExposureOperations(access, InternalExposureSettings(database, tool_exposure_default_mode)),
        publication=PublicationOperations(publishers, publishing),
        deletion=ConnectorDeletionServices(
            ConnectorDeletion(database), administrator_confirmation, create_deletion_reviews(database),
            interactions, delivery,
        ),
        setup=setup,
        bindings=BindingManagement(database, MANAGED_TARGETS, find_pinned_targets, http_binding_management(http_store)),
        confirmation=administrator_confirmation,
        provider_group_mappings=AdministratorProviderGroupMappings(
            access, ObservedGroupSearchService(directory, identity.directory_issuer, identity.permission_group_claim),
            create_provider_group_mappings_service(database), administrator_confirmation,
        ),
        grants=grants,
        list_github_app_connections=list_github_app_connections,
        skill_sources=SkillSourceOperations(
            access, DatabaseSkillSourceConfigurationStore(database), DatabaseSkillSnapshotStore(database),
            open_skill_reader, SkillSourceDeletion(database), SkillSourceSetup(database, utc_now), setup.workspace_origin,
        ),
        namespace_deletion=AdministratorNamespaceDeletion(access, namespaces, administrator_confirmation),
        downstream=DownstreamOperations(
            access, queries, downstream.personal_oauth_setup, personal_oauth_redirect_uri,
            partial(_open_endpoint_check, require_public_ip),
            DownstreamConnectorCatalogLifecycle(
                create_downstream_mcp_discovery(
                    downstream_settings, create_downstream_mcp_probe(downstream_settings, downstream.credentials),
                ),
                downstream.unit_of_work, queries, identities,
            ),
        ),
    )
    facade = AdministratorOperationFacade(services)
    register_administrator_operation_tools(registrar, facade, setup, identity.membership_claim, identity.required_membership)
