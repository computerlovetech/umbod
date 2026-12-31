from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from secrets import token_urlsafe
from time import time
from uuid import UUID

from fastmcp import FastMCP
from fastmcp.utilities.authorization import AuthContext

from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.callers import CallerContext
from umbod.core.administrator import (
    AdministratorAccess,
    AdministratorChanges,
    AdministratorDiscovery,
    AdministratorInspection,
)
from umbod.core.administrator.connector_configuration.capabilities import CapabilityManagement
from umbod.core.administrator.connector_configuration.managed import ManagedConfiguration
from umbod.core.administrator.connector_configuration.capability_catalog import CapabilityCatalog
from umbod.core.administrator.connector_configuration import AdministratorConnectorConfigurationService
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.mutation import CatalogAdministratorConfigurationMutation
from umbod.core.administrator.connector_configuration.reader import CatalogAdministratorConnectorConfigurationReader
from umbod.core.administrator.connectors.deletion import ConnectorDeletion
from umbod.core.administrator.human_interaction import HumanInteractionService
from umbod.core.administrator.connectors.inventory import CatalogConnectorInventory
from umbod.core.administrator.grants.policy_changes import GroupGrantOperations
from umbod.core.administrator.grants.group_grants import DatabaseAdministratorGrantReader
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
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
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionReader, ToolCatalogStore
from umbod.core.connectors.sdk.draft_validation import SdkDraftValidation
from umbod.core.connectors.sdk.draft_validation.ports import DraftSourceValidator
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, SdkConnectorDrafts
from umbod.core.connectors.sdk.managed.administration import ManagedSdkAdministration
from umbod.core.connectors.sdk.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.sdk.managed.catalog import SdkConnectorCatalog
from umbod.core.connectors.sdk.managed.administrative_inventory import ManagedAdministrativeInventory
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration, create_target_readiness
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.binding_management import BindingManagement
from umbod.core.connectors.sdk.managed.http_binding_management import http_binding_management
from umbod.core.connectors.sdk.managed.inventory_registry import MANAGED_TARGETS
from umbod.core.connectors.sdk.managed.pinned_source import find_pinned_targets
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.installed.models import InstalledOrigin
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable
from umbod.core.connectors.sdk.setup import utc_now
from umbod.core.connectors.sdk.setup.factory import create_authorized_sdk_setup
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace,
    NamespaceManagement,
    NamespaceWriteResult,
    SaveSharedNamespace,
    SaveSharedNamespaceDescription,
    SharedNamespaceView,
)
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.identity_directory import ObservedGroupSearchService
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.mcp_registry import RegistryPage, RegistrySearch, RegistryUnavailable
from umbod.core.invocation import DatabaseApprovalNonceStore, DatabaseConnectorInvocationPolicyStore
from umbod.core.permissions import NoopPermissionChangeNotifier
from umbod.core.permissions.composition import compose_connector_permission_catalog
from umbod.core.permissions.factories import create_existing_group_permission_patcher, create_group_permission_store
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.signals import SignalPublisher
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
    open_official_mcp_registry, open_sdk_draft_validator,
)
from umbod.sdk_runtime import create_sdk_http_store, open_admin_sdk_runtime
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.mcp.elicitation import McpConfirmation
from umbod.mcp.sdk_drafts import SdkDraftAccess, SdkDraftSettings, SdkDraftValidationRuntime, register_sdk_drafts
from umbod.mcp.connector_setup import ConnectorSetup
from umbod.mcp.connector_setup_inspection import ConnectorSetupInspector
from umbod.mcp.connector_setup_operations import ConnectorSetupOperations
from umbod.mcp.sdk_setup_submission import submission_presentation
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools import McpObservedToolRegistrar, McpToolRegistry

from .authorization import current_administrator_is_authorized
from .confirmation import AdministratorConfirmation
from .connector_configuration.catalog import AdministratorConfigurationCatalog
from .downstream import DownstreamOperations
from .grants import AdministratorGrantOperations
from .group_operations import AdministratorGroupOperations
from .review_delivery import ReviewDelivery
from umbod.core.administrator.action_reviews import create_action_reviews
from umbod.core.tool_exposure import BuiltinProvider, ExposureDefaults, ExposureMode
from umbod.core.system_settings.group_exposure import GroupExposureService
from umbod.core.system_settings.provider_exposure import ExposureStore, InternalExposureSettings
from umbod.core.system_settings.provider_group_mappings import create_provider_group_mappings_service
from .internal_exposure import InternalExposureOperations
from .provider_group_mappings import AdministratorProviderGroupMappings
from .operation_facade import AdministratorOperationFacade
from .services import AdministratorServices, DeletionServices, ListGitHubAppConnections
from .skill_sources import OpenSkillReader, SkillSourceOperations
from .sdk import SdkOperations
from .principal import current_administrator_principal
from .revisions import RevisionOperations
from umbod.core.connectors.sdk.managed.http_revision_store import revision_targets
from umbod.core.connectors.sdk.managed.revision_application_store import DatabaseRevisionApplicationStore, DatabaseRevisionReviewStore
from .personal_oauth import PresentedOAuth, present_oauth
from .personal_oauth_operations import PersonalOAuthOperations
from .personal_tools import PersonalToolOperations
from .publication import PublicationOperations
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


_VALIDATION_CONCURRENCY = 1
_VALIDATION_DEADLINE_SECONDS = 8.0


def _build_sdk_draft_validation(database: Database, validator: DraftSourceValidator) -> SdkDraftValidation:
    return SdkDraftValidation(
        SdkConnectorDrafts(DatabaseDraftStore(database)),
        validator,
        max_concurrent_validations=_VALIDATION_CONCURRENCY,
    )


async def register_administrator_tools(
    server: FastMCP,
    publisher: McpInvocationPublisher,
    database: Database,
    *,
    identity: AdministratorIdentityPolicy,
    registry: GrantTargetRegistry,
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
    draft_settings: Callable[[], SdkDraftSettings],
    sdk_execution_available: Callable[[], bool],
    ciphers: ConnectorCiphers,
    application_failures: SignalPublisher[ApplicationFailure],
) -> SdkDraftValidationRuntime:
    registrar = McpToolRegistry(server).observed(publisher)
    downstream = await create_downstream_mcp_stores(
        ciphers.downstream_mcp, database,
        oauth_application_encryption_available=ciphers.oauth_application_encryption_available,
    )
    draft_validation = SdkDraftValidationRuntime(
        open_validator=partial(
            open_sdk_draft_validator,
            max_processes=_VALIDATION_CONCURRENCY,
            deadline_seconds=_VALIDATION_DEADLINE_SECONDS,
        ),
        build_validation=partial(_build_sdk_draft_validation, database),
        application_failures=application_failures,
    )
    administrator_authorized = partial(current_administrator_is_authorized, identity.membership_claim, identity.required_membership)
    access = SdkDraftAccess(
        server, draft_settings, administrator_authorized,
        resolve_author=identity.resolve_author, application_failures=application_failures,
    )
    delivery = create_delivery(access.require_author)
    interactions = HumanInteractionService()
    http_store = create_sdk_http_store(database, ciphers)

    @asynccontextmanager
    async def sdk_administration() -> AsyncIterator[ManagedSdkAdministration]:
        async with open_admin_sdk_runtime() as preparation:
            yield await create_managed_sdk_administration(
                database, preparation,
                http_store,
                supported_deployment=sdk_execution_available(),
            )

    sdk_setup = create_authorized_sdk_setup(database, http_store, clock=utc_now, authoring=access.check_access)
    sdk_catalog = DatabaseManagedConnectorCatalogStore(database)
    try:
        installed = any(isinstance(item.origin, InstalledOrigin) for item in await sdk_catalog.list_connectors())
    except ManagedCatalogUnavailable:
        installed = False

    async def setup_access() -> bool:
        return access.has_author()

    async def authorize_setup(context: AuthContext) -> bool:
        return access.authorize(context) if installed else await access.authorize_resource(context)

    setup = ConnectorSetupOperations(
        sdk=sdk_setup,
        downstream=DownstreamSetupService(database, clock=utc_now, cipher=ciphers.downstream_mcp),
        sdk_access=setup_access,
    )

    def oauth_workflow() -> PersonalOAuthAdministration[PresentedOAuth]:
        return create_personal_oauth_administration(
            store=downstream.personal_oauth_setup,
            enabled=personal_connections.enabled and personal_connections.oauth_enabled,
            redirect_uri=personal_oauth_redirect_uri, provider=setup_provider,
            failures=PublishingOAuthFailureObserver(application_failures, oauth_correlation(), operation="validate_setup"),
            present=present_oauth,
        )

    inspector = ConnectorSetupInspector(database)
    personal_oauth = PersonalOAuthOperations(personal_connections, oauth_workflow)
    await _register_administrator_operations(
        registrar.for_provider(BuiltinProvider.ADMINISTRATOR), identity, database, downstream=downstream,
        registry=registry,
        personal_connections=personal_connections, open_skill_reader=open_skill_reader, list_github_app_connections=list_github_app_connections,
        downstream_settings=downstream_settings, require_public_ip=require_public_ip,
        personal_oauth_redirect_uri=personal_oauth_redirect_uri,
        tool_exposure_default_mode=tool_exposure_default_mode,
        setup=ConnectorSetup(
            access, inspector, setup, workspace_origin, personal_oauth, delivery, interactions, require_public_ip,
        ),
        delivery=delivery, interactions=interactions,
        sdk_administration=sdk_administration,
        sdk_inventory=ManagedAdministrativeInventory(database, create_target_readiness(database, http_store), sdk_execution_available),
        authors=access, validation=draft_validation, http_store=http_store, sdk_catalog=sdk_catalog,
    )
    review_access = register_setup_app(server, authorize_setup, delivery, administrator_authorized)
    register_setup_actions(registrar, authorize_setup, sdk_setup, sdk_administration, access.require_author)
    register_sdk_drafts(
        server, registrar.for_provider(BuiltinProvider.SDK_AUTHORING), database, access, draft_validation,
        submission_presentation=submission_presentation(database),
    )
    server.add_middleware(ConnectorAuthoringVisibility(access, review_access, installed=installed))
    return draft_validation


async def _register_administrator_operations(
    registrar: McpObservedToolRegistrar,
    identity: AdministratorIdentityPolicy,
    database: Database,
    *,
    registry: GrantTargetRegistry,
    tool_exposure_default_mode: ExposureMode,
    list_github_app_connections: ListGitHubAppConnections,
    open_skill_reader: OpenSkillReader,
    downstream: DownstreamMcpStores,
    downstream_settings: DownstreamMcpInfrastructureSettings,
    require_public_ip: bool,
    setup: ConnectorSetup,
    delivery: ReviewDelivery,
    interactions: HumanInteractionService,
    authors: SdkDraftAccess,
    sdk_catalog: DatabaseManagedConnectorCatalogStore,
    sdk_inventory: ManagedAdministrativeInventory,
    validation: SdkDraftValidationRuntime,
    http_store: DatabaseSdkHttpAuthenticationStore,
    personal_oauth_redirect_uri: str,
    personal_connections: PersonalConnectionsConfig,
    sdk_administration: Callable[[], AbstractAsyncContextManager[ManagedSdkAdministration]],
) -> None:
    group_permissions = await create_group_permission_store(database)
    activations = await create_capability_activation_store(database)
    publishing = await create_connector_publishing_store(database)
    permission_targets = compose_connector_permission_catalog(
        StoreBackedDownstreamCapabilityCatalog(downstream.definitions, downstream.catalogs),
        downstream.definitions, publishing, activations,
        sdk_catalog,
    )
    catalog = AdministratorConfigurationCatalog(downstream.definitions, downstream.catalogs)
    descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    defaults = ExposureDefaults(tool_exposure_default_mode)
    exposure = ExposureStore(database, defaults)
    policies = DatabaseConnectorInvocationPolicyStore(database)

    async def downstream_catalog() -> tuple[ConnectorDefinitionReader, ToolCatalogStore]:
        return downstream.definitions, downstream.catalogs

    capability_catalog = CapabilityCatalog(
        downstream=downstream_catalog, sdk=SdkConnectorCatalog(sdk_catalog),
        sdk_description=DatabaseManagedCapabilityDescriptionReader(database).read,
        activations=activations, policies=policies,
    )

    def capability_management(administration: ManagedSdkAdministration) -> ManagedConfiguration:
        async def sdk() -> ManagedSdkAdministration:
            return administration

        capabilities = CapabilityManagement(
            capability_catalog, descriptions, CapabilityMutation(database, descriptions, defaults), publishing, sdk, exposure,
        )
        return ManagedConfiguration(
            database, capabilities, group_permissions, NoopPermissionChangeNotifier(), access,
            partial(current_administrator_principal, identity.membership_claim),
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
    queries = DownstreamConnectorQueries(
        downstream.definitions, downstream.credentials, downstream.catalogs, downstream.health, publishing,
    )
    publisher = DownstreamConnectorPublisher(publishing, queries, downstream.unit_of_work, personal_oauth_redirect_uri)
    revisions = DatabaseRevisionReviewStore(database, revision_targets(http_store))
    administrator_confirmation = AdministratorConfirmation(access, confirmation, identity.membership_claim)
    grant_reader = DatabaseAdministratorGrantReader(database, registry=registry)
    grants = AdministratorGrantOperations(
        access,
        grant_reader,
        GroupExposureService(database, access, tool_exposure_default_mode, registry=registry),
        GroupGrantOperations(
            access=access,
            skills=DatabaseSkillGrantService(database, registry=registry),
            connectors=create_existing_group_permission_patcher(
                database, permission_targets, NoopPermissionChangeNotifier(),
            ),
            namespaces=create_namespace_group_access_patcher(database=database, issuer=identity.filesystem_issuer),
        ),
    )
    directory = DatabaseIdentityDirectory(database)
    services = AdministratorServices(
        AdministratorDiscovery(
            access, CatalogConnectorInventory(downstream.definitions, publishing, sdk_inventory),
            groups, permission_targets,
            directory, namespaces, registry=_PublicMcpRegistry(),
            skills=DatabaseSkillGrantCatalogueReader(database, registry=registry),
            issuer=identity.directory_issuer,
            permission_group_claim=identity.permission_group_claim,
        ),
        AdministratorInspection(access, configuration),
        AdministratorChanges(access, configuration, namespaces),
        AdministratorGroupOperations(access, groups),
        identity.membership_claim,
        SdkOperations(
            access, sdk_administration, capability_management,
            RevisionOperations(
                access, authors, database, validation, revisions, revisions,
                DatabaseRevisionApplicationStore(database, revision_targets(http_store)), open_admin_sdk_runtime, setup.workspace_origin,
            ),
        ),
        PersonalToolOperations(
            access, personal_connections, downstream.personal_tool_administration,
        ),
        InternalExposureOperations(access, InternalExposureSettings(database, tool_exposure_default_mode)),
        publication=PublicationOperations(publisher, publishing),
        deletion=DeletionServices(
            ConnectorDeletion(database), administrator_confirmation,
            create_action_reviews(database, namespace_issuer=identity.filesystem_issuer, registry=registry),
            interactions, delivery,
        ),
        setup=setup,
        bindings=BindingManagement(database, MANAGED_TARGETS, find_pinned_targets, http_binding_management(http_store)),
        provider_group_mappings=AdministratorProviderGroupMappings(
            access, ObservedGroupSearchService(directory, identity.directory_issuer, identity.permission_group_claim),
            create_provider_group_mappings_service(database),
        ),
        grants=grants,
        list_github_app_connections=list_github_app_connections,
        skill_sources=SkillSourceOperations(
            access, DatabaseSkillSourceConfigurationStore(database, registry=registry),
            DatabaseSkillSnapshotStore(database, registry=registry),
            open_skill_reader, SkillSourceSetup(database, utc_now, registry=registry), setup.workspace_origin,
        ),
        downstream=DownstreamOperations(
            access, queries, downstream.personal_oauth_setup, personal_oauth_redirect_uri,
            partial(_open_endpoint_check, require_public_ip),
            DownstreamConnectorCatalogLifecycle(
                create_downstream_mcp_discovery(
                    downstream_settings, create_downstream_mcp_probe(downstream_settings, downstream.credentials),
                ),
                downstream.unit_of_work, queries,
            ),
        ),
    )
    facade = AdministratorOperationFacade(services)
    register_administrator_operation_tools(registrar, facade, setup, identity.membership_claim, identity.required_membership)
