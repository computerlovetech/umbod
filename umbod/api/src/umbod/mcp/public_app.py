import asyncio
from enum import Enum
from functools import partial
import logging
import random
import secrets
import time

from umbod.core.access_logging.adapters.routing import DispatchRoute, select_access_route
from umbod.core.diagnostics import ApplicationFailure, PublishingSignalFailureHandler
from umbod.core.signals import SignalPublisher
from umbod.mcp.middleware.capability_completion import McpCapabilityCompletionMiddleware

from umbod.infrastructure import create_downstream_mcp_discovery, create_downstream_mcp_probe
from umbod.mcp.connectors.downstream_mcp.ports import DownstreamClientFactory
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.infrastructure import create_personal_connector_inventory, create_personal_mcp_transport, oauth_correlation, oauth_token_provider, open_personal_refresh_service
from umbod.core.connectors.downstream_mcp.personal.connections import PersonalCaller
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshService
from umbod.core.diagnostics.oauth import PublishingOAuthFailureObserver
from umbod.core.connectors.downstream_mcp.management import utc_clock
from umbod.core.connectors.downstream_mcp.personal.tools import DisabledPersonalToolRuntime, PersonalToolRuntime
from umbod.mcp.connectors.downstream_mcp.personal_discovery import PersonalDiscoveryOperations
from umbod.mcp.connectors.downstream_mcp.personal_runtime import McpPersonalCallerProvider, McpPersonalToolRuntime, PersonalExecutionCaller, PersonalDiscoveryMiddleware, PersonalToolReservationMiddleware, personal_tool_permission_check

from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.downstream_mcp.stores.personal.tools.catalogue import import_personal_tool_catalogue
from umbod.core.connectors.downstream_mcp.stores import create_downstream_mcp_stores
from umbod.infrastructure import (
    ConfiguredPersistenceRuntimeProvider,
    ServerCompatibility,
    create_encrypted_webhook_store,
    create_routed_events_compatibility,
    open_sdk_tool_runtime,
)

from collections.abc import AsyncIterator, Callable
from umbod.installed_startup import start_installed_connectors
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from pathlib import Path
from key_value.aio.protocols import AsyncKeyValue
from umbod.build_identity import UMBOD_RELEASE, UMBOD_REVISION
from umbod.http_metadata import HttpMetadataStarlette
from fastmcp import FastMCP
from fastmcp_events import WebhookDelivery
from fastmcp.server.auth import AuthContext
from fastmcp.server.middleware import AuthMiddleware, Middleware
from mcp.server.request_state import RequestStateSecurity
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send
from umbod.config.group_membership import ConfiguredGroupMembershipSource
from umbod.core.invocation import StoredConnectorInvocationPolicy
from umbod.core.invocation.policy_store import read_ask_policy_keys
from umbod.mcp.connectors.downstream_mcp.runtime import DownstreamDiscoveryRuntime, DownstreamDiscoveryStores as DownstreamRuntimeStores, DownstreamDiscoveryUnavailable, create_downstream_discovery_runtime
from umbod.mcp.agent_instructions import register_agent_instructions
from umbod.mcp.administrator.gateway import mount_administrator_gateways
from umbod.mcp.agent_behaviour.composition import register_configured_agent_behaviour
from umbod.mcp.sdk_draft_names import SDK_DRAFT_CHANGE_TOOL_NAMES
from umbod.mcp.sdk_drafts import SdkDraftValidationRuntime
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST, reset_request_connector_scope, set_request_connector_scope
from umbod.core.connectors.sdk.managed.inventory_registry import MANAGED_TARGETS
from umbod.mcp.connectors.sdk.http_execution import http_execution_target
from umbod.mcp.connectors.sdk.target_execution import ExecutionTargets
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.mcp.connectors.sdk.admission import SdkAccess
from umbod.mcp.connectors.sdk.execution import SdkExecution, SdkRuntimePool
from umbod.mcp.connectors.sdk.read_routes import reserve_managed_reads
from umbod.mcp.connectors.sdk.code_names import managed_tool_name
from umbod.mcp.connectors.sdk.tool_routes import reserve_managed_tools
from umbod.mcp.connectors.sdk.permissions import CachedSdkAuthority
from umbod.mcp.auth.capability_permissions import PersistedCapabilityPermissions, PersistedCapabilityAuthority
from umbod.core.capabilities import (
    CapabilityPermissionPolicy, UnrestrictedCapabilityPermissionPolicy,
)
from umbod.mcp.connectors.sdk.provider import ManagedSdkProvider, SdkVisibility
from umbod.mcp.connectors.sdk.request import SdkRequestCaller
from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.sdk_runtime import create_sdk_http_store
from umbod.core.connectors.sdk.managed.runtime_projection import DatabaseSdkProjection
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_observed_mcp_http_app, eligible_event_request
from umbod.mcp.logging.disconnect import create_disconnect_signal
from umbod.mcp.logging.protocol import create_protocol_signal
from umbod.hosting.servers.administrator import ADMINISTRATOR_SENSITIVE_TOOL_NAMES, register_configured_administrator_tools
from umbod.mcp.auth.transport import AuthenticatedMcpTransport, McpTransportAuthentication, UnauthenticatedMcpTransport, configured_mcp_transport_authentication, fastmcp_authentication_provider
from umbod.config.identity_policy import IdentitySource, application_identities, local_mcp_simulation_enabled
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.permissions.factories import create_group_permission_store
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, create_public_managed_auth
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware, MessageGrantReader
from umbod.mcp.auth.consent_screen import install_umbod_consent_screen
from umbod.mcp.auth.debug_middleware import MCPAuthDebugMiddleware
from umbod.mcp.auth.factory import MCPAuthProvider, MCPAuthProviderFactory
from umbod.mcp.context import PublicAppConfig, PublicAppRuntimeContext
from umbod.core.invocation import DatabaseApprovalNonceStore
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.mcp.connectors.approval import McpConnectorInvocationApprovalPolicy
from umbod.mcp.connectors.approval_principal import CurrentInvocationApprovalCallerCapture
from umbod.mcp.connectors.approval_state import APPROVAL_TTL_SECONDS, ApprovalStateCodec, random_approval_token
from umbod.mcp.connectors.client_notifications import install_tool_list_changed_notifier
from umbod.mcp.telemetry import McpTelemetryDependencies
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from umbod.mcp.logging import McpAuditIdentityAdapter
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.signals import McpInvocationPublisher, SignalToolExecutionPipelineFactory
from umbod.mcp.connectors.downstream_mcp.inventory import shared_tool_inventory
from umbod.mcp.middleware import McpAuditMiddleware, McpResponseMetadataMiddleware
from umbod.mcp.middleware.protocol_metrics import McpProtocolMetricsMiddleware
from umbod.core.messaging.event_reader import JournalReader
from umbod.core.messaging.event_service import EventService
from umbod.core.messaging.routed_provider import RoutedEventProvider
from umbod.mcp.events import FilesystemEvents, PublicEvents, RoutedEvents
from umbod.mcp.filesystem import (
    RuntimeFilesystemGroupClaimFields,
    StaticFilesystemGroupClaimFields,
    create_filesystem_mcp_app,
)
from umbod.mcp.public_tools import diagnostics_provider, filesystem_provider, public_exposure
from umbod.mcp.tools.gateway.composition import install_tool_exposure
from umbod.mcp.tools import McpToolRegistry
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.core.connectors.downstream_mcp.adapters.settings import (
    downstream_mcp_infrastructure_settings_from_app_config,
)
from umbod.mcp.connectors.downstream_mcp.coordinator import DownstreamDiscoveryAdapters, DownstreamDiscoveryCoordinator, DownstreamDiscoveryCoordinatorOptions, DownstreamDiscoveryStores, create_downstream_discovery_coordinator
from umbod.mcp.connectors.downstream_mcp import ConnectorAwareDownstreamMcpToolProvider, GroupDownstreamToolPermissionPolicy, UnrestrictedDownstreamToolPermissionPolicy
from umbod.mcp.connectors.downstream_mcp.permissions import DownstreamToolPermissionPolicySource, InstanceAwareDownstreamToolPermissionPolicy
from umbod.core.permissions.stores.service import GroupPermissionStoreService
from umbod.mcp.live_permission_updates import GroupPermissionStateReloader, RuntimeGroupPermissionSynchronizer
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp.authorization import managed_capability_permission_check, connector_capability_permission_check
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.config import AppConfig, load_server_app_config
from umbod.mcp.settings import MCPAppSettings
from umbod.mcp.skills import PublishedSkillCatalogProvider
from umbod.mcp.skills.extension import PublishedSkillsExtension
from umbod.core.responses import ToolResponseMetadataFactory
from umbod.core.skills import DatabasePublishedSkillReader
from umbod.mcp.usage import McpUsageRuntime, create_mcp_usage_runtime
from umbod.mcp.messaging import McpMessagingAdapterFactory, RuntimeProjectionHealth, RuntimeProjectionSynchronizer
from umbod.mcp.messaging.lifecycle import (
    INITIAL_RUNTIME_STATE_SYNC_TIMEOUT_SECONDS, bootstrap_projection, projection_adapters, start_projection,
)

_CORS_HEADERS = {'Access-Control-Allow-Origin': '*'}
_MCP_HTTP_PATH = '/mcp'
_HEALTH_ROUTE = '/system/health'
_LOGO_ROUTE = '/assets/logo.png'
_LOGO_FILE = Path(__file__).resolve().parent / 'assets' / 'logo.png'
logger = logging.getLogger(__name__)


class GroupPermissionRuntime(Enum):
    UNCONFIGURED = "unconfigured"


async def configured_mcp_connector_adapters(
    settings: MCPAppSettings, persistence_runtime: PersistenceRuntime,
) -> tuple[ConnectorCiphers, DownstreamClientFactory]:
    ciphers = ConnectorCiphers.from_settings(settings.connector_security)
    downstream_client_factory = await create_configured_downstream_client_factory(
        settings, persistence_runtime.database, ciphers=ciphers,
    )
    return ciphers, downstream_client_factory


async def build_mcp(
    settings: MCPAppSettings,
    auth_provider: MCPAuthProvider | None,
    persistence_runtime: PersistenceRuntime,
    group_permission_runtime_state: InMemoryGroupConnectorToolPermissions | None,
) -> FastMCP:
    ciphers, downstream_client_factory = await configured_mcp_connector_adapters(settings, persistence_runtime)
    authentication = UnauthenticatedMcpTransport() if auth_provider is None else AuthenticatedMcpTransport(auth_provider)
    return await build_mcp_with_adapters(
        settings, authentication, persistence_runtime,
        GroupPermissionRuntime.UNCONFIGURED if group_permission_runtime_state is None else group_permission_runtime_state,
        telemetry=create_configured_mcp_telemetry(settings), downstream_client_factory=downstream_client_factory,
        ciphers=ciphers,
        registry=auth_provider.registry if isinstance(auth_provider, PublicManagedMultiAuth) else application_identities(settings).registry,
    )


async def build_mcp_with_adapters(
    settings: MCPAppSettings,
    authentication: McpTransportAuthentication,
    persistence_runtime: PersistenceRuntime,
    group_permission_runtime_state: InMemoryGroupConnectorToolPermissions | GroupPermissionRuntime,
    *,
    telemetry: McpTelemetryDependencies,
    downstream_client_factory: DownstreamClientFactory,
    ciphers: ConnectorCiphers,
    registry: GrantTargetRegistry,
) -> FastMCP:
    mcp, _ = await build_mcp_with_events(
        settings, authentication, persistence_runtime, group_permission_runtime_state,
        telemetry=telemetry, downstream_client_factory=downstream_client_factory,
        ciphers=ciphers, delivery_factory=_webhook_delivery, registry=registry,
        compatibility=public_events_compatibility(),
    )
    return mcp


def _webhook_delivery(store: AsyncKeyValue) -> WebhookDelivery:
    return WebhookDelivery(store=store)


def public_events_compatibility() -> ServerCompatibility:
    return create_routed_events_compatibility(
        (("chatgpt", "original"), ("openai_mcp", "original")), eligible_event_request,
    )


async def build_mcp_with_events(
    settings: MCPAppSettings,
    authentication: McpTransportAuthentication,
    persistence_runtime: PersistenceRuntime,
    group_permission_runtime_state: InMemoryGroupConnectorToolPermissions | GroupPermissionRuntime,
    *,
    telemetry: McpTelemetryDependencies,
    downstream_client_factory: DownstreamClientFactory,
    ciphers: ConnectorCiphers,
    delivery_factory: Callable[[AsyncKeyValue], WebhookDelivery],
    registry: GrantTargetRegistry,
    compatibility: ServerCompatibility,
) -> tuple[FastMCP, PublicEvents]:
    auth_provider = fastmcp_authentication_provider(authentication)
    if isinstance(auth_provider, PublicManagedMultiAuth) and auth_provider.registry is not registry:
        raise ValueError("Managed authentication and configured registrations must share a registry")
    if not isinstance(group_permission_runtime_state, (InMemoryGroupConnectorToolPermissions, GroupPermissionRuntime)):
        raise TypeError("Expected group permissions or GroupPermissionRuntime.UNCONFIGURED")
    configured_groups = isinstance(group_permission_runtime_state, InMemoryGroupConnectorToolPermissions)
    await persistence_runtime.readiness.ensure_ready()
    await import_personal_tool_catalogue(persistence_runtime.database, ciphers.downstream_mcp)
    audit_recorder = telemetry.audit_recorder
    metrics_recorder = telemetry.metrics_recorder
    invocation_log_sink = telemetry.invocation_log_sink
    signals = create_mcp_signals(invocation_log_sink, metrics_recorder, audit_recorder, telemetry.application_failures)
    usage_runtime = create_mcp_usage_runtime(settings, persistence_runtime.database, signals, telemetry.application_failures)
    publisher = McpInvocationPublisher(signals)
    sdk_pool = SdkRuntimePool(partial(
        open_sdk_tool_runtime, maximum_uploaded_file_bytes=settings.mcp.maximum_uploaded_file_bytes,
    )) if (
        auth_provider is not None and configured_groups
    ) else None

    draft_validation: SdkDraftValidationRuntime | None = None
    shared_administrator = settings.mcp_administrator.hosting == 'shared'
    administrator_tools_enabled = shared_administrator and settings.feature_toggles.mcp_administrator_enabled
    reserved_builtin_names = ADMINISTRATOR_SENSITIVE_TOOL_NAMES if administrator_tools_enabled else SDK_DRAFT_CHANGE_TOOL_NAMES

    @asynccontextmanager
    async def lifespan(server: FastMCP) -> AsyncIterator[dict[str, object]]:
        async with usage_runtime.lifespan(server), AsyncExitStack() as stack:
            if sdk_pool is not None:
                await stack.enter_async_context(sdk_pool.lifespan())
            if draft_validation is not None:
                await stack.enter_async_context(draft_validation.lifespan(auth_provider is not None))
            yield {}

    middleware: list[Middleware] = [McpCapabilityCompletionMiddleware(signals.capability_completed, McpAuditIdentityAdapter(), PublishingSignalFailureHandler(telemetry.application_failures), time.monotonic, time.time_ns), McpResponseMetadataMiddleware(), McpProtocolMetricsMiddleware(metrics_recorder, time.monotonic, telemetry.application_failures), McpAuditMiddleware(recorder=audit_recorder, identity_source=McpAuditIdentityAdapter(), exposure_mode="provider", sensitive_tool_names=reserved_builtin_names, administrator_tools_enabled=administrator_tools_enabled)]
    approval_state_key = settings.connector_security.approval_state_key
    if not approval_state_key:
        if settings.admin_authentication.environment == 'production':
            raise ValueError('Connector approval state key is required in production')
        approval_state_key = secrets.token_urlsafe(48)
    mcp = FastMCP(name=settings.runtime.app_name, version=UMBOD_RELEASE, auth=auth_provider, middleware=middleware, lifespan=lifespan, request_state_security=RequestStateSecurity(keys=[approval_state_key], ttl=300.0, audience=f'{settings.runtime.app_name}:connector-approval'))
    membership_source = ConfiguredGroupMembershipSource(settings, persistence_runtime.database)
    caller_snapshots = McpCallerSnapshotMiddleware(
        mcp, membership_source, MessageGrantReader(persistence_runtime.database, registry),
    )
    skills = PublishedSkillCatalogProvider(
        mcp, membership_source, DatabasePublishedSkillReader(persistence_runtime.database, registry=registry),
    )
    filesystem_app = create_filesystem_mcp_app(
        settings, persistence_runtime.database, mcp,
        RuntimeFilesystemGroupClaimFields(group_permission_runtime_state)
        if configured_groups
        else StaticFilesystemGroupClaimFields(settings.mcp.permission_group_claim),
        publisher, telemetry.application_failures, registry=registry,
    )
    mcp.caller_snapshot_middleware = caller_snapshots
    if configured_groups or isinstance(auth_provider, PublicManagedMultiAuth):
        shared_check = connector_capability_permission_check(group_permission_runtime_state, mcp) if configured_groups else _unrestricted_shared_capability
        auth_check = managed_capability_permission_check(
            mcp, personal_tool_permission_check(shared_check), skills, filesystem_app.visibility.admits_managed,
        )
        if settings.mcp.auth_debug_enabled:
            mcp.add_middleware(MCPAuthDebugMiddleware(auth=auth_check, permission_group_claim=settings.mcp.permission_group_claim))
        else:
            mcp.add_middleware(AuthMiddleware(auth=auth_check))
    invocation_policy_store = DatabaseConnectorInvocationPolicyStore(persistence_runtime.database)
    invocation_policy = McpConnectorInvocationApprovalPolicy(StoredConnectorInvocationPolicy(invocation_policy_store), nonce_store=DatabaseApprovalNonceStore(persistence_runtime.database), state_codec=ApprovalStateCodec(clock=time.time, random_token=random_approval_token, ttl_seconds=APPROVAL_TTL_SECONDS), caller_capture=CurrentInvocationApprovalCallerCapture())
    mcp.usage_runtime = usage_runtime
    mcp.usage_identity_issuer = settings.oidc.issuer_url
    mcp.invocation_signals = signals
    mcp.execution_pipelines = SignalToolExecutionPipelineFactory(signals, invocation_policy)
    mcp.metrics_recorder = metrics_recorder
    mcp.persistence_runtime = persistence_runtime
    mcp.group_connector_tool_permissions = group_permission_runtime_state if configured_groups else None
    mcp.permission_group_claim = settings.mcp.permission_group_claim
    mcp.capability_description_overrides = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(persistence_runtime.database).create()
    if shared_administrator:
        draft_validation = await register_configured_administrator_tools(
            mcp, publisher, settings, persistence_runtime,
            ciphers=ciphers, application_failures=telemetry.application_failures, registry=registry,
        )
    tools = McpToolRegistry(mcp)
    filesystem_app.mount(mcp)
    event_service = EventService(persistence_runtime.database, approval_state_key)
    store = create_encrypted_webhook_store(persistence_runtime, encryption_key=approval_state_key)
    events = PublicEvents(
        delivery_factory(store), caller_snapshots,
        FilesystemEvents(filesystem_app.visibility, JournalReader(event_service, filesystem_app.event_provider)),
        RoutedEvents(caller_snapshots, JournalReader(event_service, RoutedEventProvider(approval_state_key))),
        compatibility,
    )
    mcp.add_extension(events)
    mcp.server_compatibility = compatibility
    tools.mount(skills)
    mcp.add_extension(PublishedSkillsExtension(skills, caller_snapshots))
    register_configured_agent_behaviour(
        mcp, tools.observed(publisher), persistence_runtime.database,
        allow_local=settings.admin_authentication.environment != 'production',
        reporting_enabled_by_default=local_mcp_simulation_enabled(settings),
    )
    capability_authority = PersistedCapabilityAuthority(
        mcp, membership_source,
        group_permission_runtime_state.group_claim_fields if configured_groups else (settings.mcp.permission_group_claim,),
    )
    execution_permissions = (
        PersistedCapabilityPermissions(
            persistence_runtime.database, capability_authority,
            default_mode=settings.mcp.tool_exposure_default_mode,
        )
        if configured_groups or auth_provider is not None or settings.mcp.auth_mode != "none"
        else UnrestrictedCapabilityPermissionPolicy()
    )
    policies = await public_exposure(persistence_runtime.database, settings)
    exposure = install_tool_exposure(
        mcp, publisher, policies, timeout_seconds=settings.mcp.connector_code_execution_timeout_seconds,
        connector_mode=settings.mcp.tool_exposure_default_mode,
    )
    exposure.mount_filesystem(filesystem_provider(mcp, filesystem_app.provider, exposure.routing.searchable))
    tools.mount_gateway(diagnostics_provider(mcp, exposure.routing.searchable), exposure)
    if administrator_tools_enabled:
        mount_administrator_gateways(tools, exposure)
    shared_downstream_permissions = GroupDownstreamToolPermissionPolicy(group_permission_runtime_state, mcp) if configured_groups else UnrestrictedDownstreamToolPermissionPolicy()
    downstream_permission_policy = InstanceAwareDownstreamToolPermissionPolicy(mcp, shared_downstream_permissions)
    await _register_downstream_mcp_provider(tools, settings, downstream_permission_policy, execution_permissions, membership_source, persistence_runtime.database, downstream_client_factory=downstream_client_factory, application_failures=telemetry.application_failures, ciphers=ciphers, reserved_tool_names=reserved_builtin_names)
    sdk_provider: ManagedSdkProvider | None = None
    if sdk_pool is not None and configured_groups:
        sdk_caller = SdkRequestCaller(mcp)
        sdk_visibility = SdkVisibility(sdk_caller, CachedSdkAuthority(mcp, group_permission_runtime_state), sdk_pool)
        sdk_http_authentication = create_sdk_http_store(persistence_runtime.database, ciphers)
        target_readiness = create_target_readiness(persistence_runtime.database, sdk_http_authentication)
        access = SdkAccess(
            persistence_runtime.database, capability_authority, sdk_caller,
            ExecutionTargets(MANAGED_TARGETS, (http_execution_target(sdk_http_authentication, oauth_token_provider()),)),
            settings.mcp.tool_exposure_default_mode,
        )
        sdk_execution = SdkExecution(
            access, DatabasePinnedSdkSourceReader(persistence_runtime.database), sdk_pool,
            mcp.execution_pipelines, settings.connector_read_operations, approval_state_key.encode(),
        )
        sdk_provider = ManagedSdkProvider(
            DatabaseSdkProjection(persistence_runtime.database, target_readiness),
            sdk_visibility, sdk_execution, routing=exposure.routing,
            max_file_bytes=settings.mcp.maximum_uploaded_file_bytes,
            response_factory=ToolResponseMetadataFactory(UMBOD_RELEASE, UMBOD_REVISION),
        )
        mcp.managed_sdk_provider = sdk_provider
        _register_connector_provider(tools, sdk_provider)
    reserve_managed_reads(mcp, sdk_provider)
    reserve_managed_tools(mcp, sdk_provider)
    exposure.reserve_namespace(managed_tool_name, sdk_provider)
    register_agent_instructions(mcp)
    mcp.middleware.insert(0, caller_snapshots)
    return mcp, events


def _unrestricted_shared_capability(_context: AuthContext) -> bool:
    return True


def _register_connector_provider(
    tools: McpToolRegistry,
    provider: ConnectorAwareDownstreamMcpToolProvider | ManagedSdkProvider,
) -> None:
    tools.mount(provider)
    tools.mount_gateway(provider, tools.server.tool_exposure_runtime)


async def _register_downstream_mcp_provider(tools: McpToolRegistry, settings: MCPAppSettings, permission_policy: DownstreamToolPermissionPolicySource, execution_permissions: CapabilityPermissionPolicy, membership_source: ConfiguredGroupMembershipSource, database: Database, *, downstream_client_factory: DownstreamClientFactory, application_failures: SignalPublisher[ApplicationFailure], ciphers: ConnectorCiphers, reserved_tool_names: frozenset[str]) -> None:
    mcp = tools.server
    infrastructure_settings = downstream_mcp_infrastructure_settings_from_app_config(settings)
    stores = await create_downstream_mcp_stores(
        ciphers.downstream_mcp, database,
        oauth_application_encryption_available=ciphers.oauth_application_encryption_available,
    )
    discovery = create_downstream_mcp_discovery(infrastructure_settings, create_downstream_mcp_probe(infrastructure_settings, stores.credentials))
    discovery_runtime = create_downstream_discovery_runtime(
        DownstreamRuntimeStores(
            personal_policies=stores.personal_tool_policies,
            definitions=stores.definitions, credentials=stores.credentials, catalogs=stores.catalogs,
            publishing=stores.publishing, activations=stores.activations,
            descriptions=mcp.capability_description_overrides,
        ),
        application_failures,
    )
    await discovery_runtime.reconcile()
    mcp.downstream_mcp_discovery_runtime = discovery_runtime
    callers = McpPersonalCallerProvider(settings, mcp)
    personal_discovery = PersonalDiscoveryOperations(discovery_runtime, callers, stores.personal_tool_discovery, mcp.group_connector_tool_permissions if settings.personal_connections.enabled and settings.personal_connections.oauth_enabled else InMemoryGroupConnectorToolPermissions(group_claim_fields=()), utc_clock, permission_policy)
    personal_runtime: PersonalToolRuntime = DisabledPersonalToolRuntime()
    if settings.personal_connections.enabled and settings.personal_connections.oauth_enabled:
        personal_transport = create_personal_mcp_transport(
            require_public_ip=settings.mcp.require_public_ip, application_failures=application_failures,
        )
        permissions = await create_group_permission_store(database)

        def open_renewal(caller: PersonalCaller) -> AbstractAsyncContextManager[PersonalRefreshService]:
            inventory = create_personal_connector_inventory(caller, stores, permissions, mcp.capability_description_overrides)
            failures = PublishingOAuthFailureObserver(application_failures, oauth_correlation(), operation="authorize")
            return open_personal_refresh_service(caller, inventory, stores, settings, utc_clock, failures)

        personal_runtime = McpPersonalToolRuntime(
            PersonalExecutionCaller(callers, membership_source), stores.personal_tool_access, stores.personal_runtime_credentials,
            personal_transport, utc_clock, settings.endpoints.site_base_url, open_renewal=open_renewal,
        )
    provider = ConnectorAwareDownstreamMcpToolProvider(discovery_runtime=discovery_runtime, personal_runtime=personal_runtime, personal_discovery=personal_discovery, definitions=stores.definitions, credentials=stores.credentials, catalogs=stores.catalogs, publishing=stores.publishing, activations=stores.activations, client_factory=downstream_client_factory, execution_permissions=execution_permissions, connector_scope='', signals=mcp.invocation_signals, execution_pipelines=mcp.execution_pipelines, reserved_tool_names=reserved_tool_names)
    mcp.invocation_signals.tool_inventory_observed.send(shared_tool_inventory(discovery_runtime.capture().records))
    mcp.downstream_mcp_tool_provider = provider
    mcp.middleware.insert(0, PersonalDiscoveryMiddleware(provider))
    mcp.add_middleware(PersonalToolReservationMiddleware(provider))
    _register_connector_provider(tools, provider)
    notifier = install_tool_list_changed_notifier(mcp)
    mcp.capability_list_change_notifier = notifier
    mcp.downstream_mcp_discovery_coordinator = create_downstream_discovery_coordinator(DownstreamDiscoveryStores(definitions=stores.definitions, catalogs=stores.catalogs, activations=stores.activations, publishing=stores.publishing, unit_of_work=stores.unit_of_work), DownstreamDiscoveryAdapters(discovery=discovery, notifier=notifier, downstream_capabilities=provider, monotonic_clock=time.monotonic, random_source=random.random, application_failures=application_failures), DownstreamDiscoveryCoordinatorOptions(refresh_interval_seconds=settings.mcp.downstream_refresh_interval_seconds, maximum_concurrency=settings.mcp.downstream_discovery_concurrency, jitter_ratio=settings.mcp.downstream_discovery_jitter_ratio, maximum_backoff_seconds=settings.mcp.downstream_discovery_maximum_backoff_seconds))
    mcp.downstream_mcp_periodic_discovery_enabled = settings.mcp.downstream_discovery_enabled

async def load_production_public_app_config() -> PublicAppConfig:
    return await load_configured_public_app_config(load_server_app_config('.env'))

async def load_configured_public_app_config(settings: AppConfig) -> PublicAppConfig:
    persistence_runtime = ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    try:
        await persistence_runtime.readiness.ensure_ready()
        if settings.installed_connectors is not None:
            await start_installed_connectors(persistence_runtime.database, settings.installed_connectors)
        return PublicAppConfig(
            settings=settings, api_base_url=api_base_url_from_settings(settings),
            persistence_runtime=persistence_runtime, telemetry=create_configured_mcp_telemetry(settings),
        )
    except BaseException:
        await persistence_runtime.shutdown()
        raise

async def create_runtime_context(config: PublicAppConfig, *, downstream_client_factory: DownstreamClientFactory, ciphers: ConnectorCiphers) -> PublicAppRuntimeContext:
    install_umbod_consent_screen()
    group_permission_runtime_state = config.group_permission_runtime_state
    if group_permission_runtime_state is None and (config.settings.mcp.auth_mode != "none" or config.auth_provider is not None):
        group_permission_runtime_state = InMemoryGroupConnectorToolPermissions(group_claim_fields=(config.settings.mcp.permission_group_claim,))
    authentication, registry = await _public_transport_authentication(config)
    persistence_runtime = config.persistence_runtime
    mcp = await build_mcp_with_adapters(
        config.settings, authentication, persistence_runtime,
        GroupPermissionRuntime.UNCONFIGURED if group_permission_runtime_state is None else group_permission_runtime_state,
        telemetry=config.telemetry, downstream_client_factory=downstream_client_factory, ciphers=ciphers,
        registry=registry,
    )
    http_app = create_observed_mcp_http_app(
        mcp, path=_MCP_HTTP_PATH, max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES,
        disconnects=create_disconnect_signal(config.telemetry.application_failures),
        protocol_observations=create_protocol_signal(config.telemetry.application_failures),
    )
    return PublicAppRuntimeContext(
        mcp=mcp, http_app=http_app, telemetry=config.telemetry, settings=config.settings,
        registry=registry,
        group_permission_runtime_state=group_permission_runtime_state, api_base_url=config.api_base_url,
        persistence_runtime=persistence_runtime,
    )

async def _public_transport_authentication(
    config: PublicAppConfig,
) -> tuple[McpTransportAuthentication, GrantTargetRegistry]:
    identities = config.identities
    if identities is IdentitySource.CONFIGURED:
        if isinstance(config.auth_provider, PublicManagedMultiAuth):
            return AuthenticatedMcpTransport(config.auth_provider), config.auth_provider.registry
        identities = application_identities(config.settings)
    if config.auth_provider is not None:
        return AuthenticatedMcpTransport(config.auth_provider), identities.registry
    if config.settings.mcp.auth_mode != 'oidc':
        return configured_mcp_transport_authentication(config.settings), identities.registry
    await config.persistence_runtime.readiness.ensure_ready()
    database = config.persistence_runtime.database
    memberships = ConfiguredGroupMembershipSource(config.settings, database)
    provider = MCPAuthProviderFactory().create_scoped_public_oidc(
        config.settings, memberships, memberships.labels,
    )
    auth = create_public_managed_auth(provider, database, identities)
    return AuthenticatedMcpTransport(auth), identities.registry


async def health_response(_request: Request) -> JSONResponse:
    return JSONResponse({'status': 'ok'})

class DynamicPublicMcpDispatcher:

    def __init__(self, app: ASGIApp, runtime: DownstreamDiscoveryRuntime, health: RuntimeProjectionHealth) -> None:
        self._app = app
        self._runtime = runtime
        self._health = health

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get('path', '')
        if logger.isEnabledFor(logging.DEBUG):
            method = scope.get('method', '')
            route_category = 'mcp' if path == _MCP_HTTP_PATH else 'other'
            if path.startswith('/mcp/proxies/'):
                route_category = 'proxy'
            logger.debug(
                'MCP HTTP request received',
                extra={
                    'mcp_event': 'http_request',
                    'mcp_http_method': method if method in {'DELETE', 'GET', 'HEAD', 'OPTIONS', 'PATCH', 'POST', 'PUT'} else 'OTHER',
                    'mcp_route_category': route_category,
                    'mcp_session_present': any(key.lower() == b'mcp-session-id' for key, _ in scope.get('headers', [])),
                },
            )
        if path.startswith(_MCP_HTTP_PATH) and not self._health.ready:
            await JSONResponse({'detail': 'Runtime synchronization unavailable'}, status_code=503)(scope, receive, send)
            return
        if not path.startswith('/mcp/proxies/'):
            if path == _MCP_HTTP_PATH:
                select_access_route(scope, DispatchRoute.MCP)
            await self._app(scope, receive, send)
            return
        path_parts = path.split('/', 4)
        public_path = '/'.join(path_parts[:4])
        downstream_subpath = f'/{path_parts[4]}' if len(path_parts) == 5 else ''
        try:
            snapshot = self._runtime.capture()
        except DownstreamDiscoveryUnavailable:
            await JSONResponse({'detail': 'Runtime synchronization unavailable'}, status_code=503)(scope, receive, send)
            return
        definition = next((definition for definition in snapshot.definitions if definition.public_path == public_path and definition.connector_id in snapshot.published_connector_ids), None)
        if definition is None:
            await JSONResponse({'detail': 'Not found'}, status_code=404)(scope, receive, send)
            return
        select_access_route(scope, DispatchRoute.MCP_PROXY)
        token = set_request_connector_scope(definition.connector_id)
        rewritten_path = f'{_MCP_HTTP_PATH}{downstream_subpath}'
        rewritten_scope = {**scope, 'path': rewritten_path, 'raw_path': rewritten_path.encode(), CONNECTOR_SCOPED_HTTP_REQUEST: True}
        try:
            await self._app(rewritten_scope, receive, send)
        finally:
            reset_request_connector_scope(token)

async def build_starlette_app(context: PublicAppRuntimeContext) -> Starlette:
    return await build_starlette_app_with_projection_bootstrap_timeout(context, timeout_seconds=INITIAL_RUNTIME_STATE_SYNC_TIMEOUT_SECONDS)


async def build_starlette_app_with_projection_bootstrap_timeout(
    context: PublicAppRuntimeContext, *, timeout_seconds: float,
) -> Starlette:
    return await _build_starlette_app(context, owns_persistence=True, projection_bootstrap_timeout_seconds=timeout_seconds)


async def build_starlette_app_with_shared_persistence(context: PublicAppRuntimeContext) -> Starlette:
    return await _build_starlette_app(context, owns_persistence=False, projection_bootstrap_timeout_seconds=INITIAL_RUNTIME_STATE_SYNC_TIMEOUT_SECONDS)


async def _build_starlette_app(
    context: PublicAppRuntimeContext, *, owns_persistence: bool, projection_bootstrap_timeout_seconds: float,
) -> Starlette:
    remote_url = f"{context.settings.endpoints.mcp_base_url.rstrip('/')}{_MCP_HTTP_PATH}"
    health = RuntimeProjectionHealth()
    context.mcp.runtime_projection_health = health

    async def runtime_health_response(request: Request) -> JSONResponse:
        if health.ready:
            return await health_response(request)
        return JSONResponse({'status': 'unavailable', 'runtime_synchronization_failed': health.failed, 'runtime_last_applied_sequence': health.last_applied_sequence}, status_code=503)

    server_card: dict[str, object] = {'$schema': 'https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json', 'name': 'tech.computerlove/umbod', 'title': 'Umbod MCP', 'version': UMBOD_RELEASE, 'description': 'Umbod MCP server for connector-backed tools.', 'remotes': [{'type': 'streamable-http', 'url': remote_url, 'supportedProtocolVersions': ['2025-06-18']}]}
    lifespan = _create_public_http_lifespan(context, owns_persistence=owns_persistence, projection_bootstrap_timeout_seconds=projection_bootstrap_timeout_seconds)
    return HttpMetadataStarlette(routes=[Route(_HEALTH_ROUTE, runtime_health_response, methods=['GET']), Route('/.well-known/mcp/server-card.json', lambda _request: JSONResponse(server_card, headers=_CORS_HEADERS), methods=['GET']), Route(_LOGO_ROUTE, lambda _request: FileResponse(_LOGO_FILE, media_type='image/png'), methods=['GET']), Mount('/', app=DynamicPublicMcpDispatcher(context.http_app, context.mcp.downstream_mcp_discovery_runtime, health))], lifespan=lifespan)

async def create_production_app() -> Starlette:
    from umbod.hosting import create_mcp_app

    return await create_mcp_app(load_server_app_config('.env'), auth_provider=None, group_permission_runtime_state=None, invocation_log_sink=None)

async def create_configured_production_app(settings: AppConfig) -> Starlette:
    from umbod.hosting import create_mcp_app

    return await create_mcp_app(settings, auth_provider=None, group_permission_runtime_state=None, invocation_log_sink=None)


def create_group_permission_runtime_synchronizer(context: PublicAppRuntimeContext) -> RuntimeGroupPermissionSynchronizer:
    notifier = context.mcp.capability_list_change_notifier
    runtime_permissions = context.group_permission_runtime_state
    if runtime_permissions is None:
        raise ValueError("Group permission synchronization requires group permission runtime state")
    reader = GroupPermissionStoreService(context.persistence_runtime.database)
    return RuntimeGroupPermissionSynchronizer(permission_state_reloader=GroupPermissionStateReloader(permission_reader=reader, runtime_permissions=runtime_permissions), client_notifier=notifier)

def _create_public_http_lifespan(
    context: PublicAppRuntimeContext, *, owns_persistence: bool, projection_bootstrap_timeout_seconds: float,
) -> object:

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        try:
            await context.persistence_runtime.readiness.ensure_ready()
            async with AsyncExitStack() as stack:
                adapters = projection_adapters(
                    stack, context.settings.mcp.messaging_transport, context.api_base_url or "", context.persistence_runtime.database,
                )
                stack.push_async_callback(context.mcp.capability_list_change_notifier.stop)
                synchronizer = await _initialize_runtime_projection(
                    context, adapters, bootstrap_timeout_seconds=projection_bootstrap_timeout_seconds,
                )
                await stack.enter_async_context(context.http_app.lifespan(context.http_app))
                if context.settings.mcp.metrics_enabled:
                    metrics_server = context.telemetry.metrics_server_factory.create()
                    await metrics_server.start()
                    stack.push_async_callback(metrics_server.stop)
                downstream_coordinator: DownstreamDiscoveryCoordinator | None = getattr(context.mcp, 'downstream_mcp_discovery_coordinator', None)
                if downstream_coordinator is not None:
                    await downstream_coordinator.initialize_downstream_capabilities()
                start_projection(stack, synchronizer)
                downstream_task = asyncio.create_task(downstream_coordinator.run()) if downstream_coordinator is not None and getattr(context.mcp, 'downstream_mcp_periodic_discovery_enabled', False) else None
                try:
                    yield
                finally:
                    if downstream_coordinator is not None:
                        downstream_coordinator.stop()
                    if downstream_task is not None:
                        downstream_task.cancel()
                        await asyncio.gather(downstream_task, return_exceptions=True)
        finally:
            usage_runtime: McpUsageRuntime = context.mcp.usage_runtime
            try:
                await usage_runtime.stop()
            finally:
                if owns_persistence:
                    await context.persistence_runtime.shutdown()
    return lifespan

async def _initialize_runtime_projection(
    context: PublicAppRuntimeContext, adapters: McpMessagingAdapterFactory, *, bootstrap_timeout_seconds: float,
) -> RuntimeProjectionSynchronizer:
    async def refresh() -> None:
        ask = await read_ask_policy_keys(context.persistence_runtime.database)
        exposure = getattr(context.mcp, "tool_exposure_runtime", None)
        policies = await public_exposure(context.persistence_runtime.database, context.settings) if exposure is not None else {}
        await context.mcp.downstream_mcp_discovery_coordinator.reconcile_downstream_capabilities()
        if context.group_permission_runtime_state is not None:
            await create_group_permission_runtime_synchronizer(context).sync_group_permissions()
        sdk_provider: ManagedSdkProvider | None = getattr(context.mcp, 'managed_sdk_provider', None)
        if sdk_provider is not None:
            await sdk_provider.reconcile()
        if exposure is not None:
            exposure.replace_exposure(policies)
        context.mcp.caller_snapshot_middleware.replace_ask_policies(ask)

    async def reconcile() -> None:
        with context.mcp.capability_list_change_notifier.refresh_capability_lists():
            await refresh()

    return await bootstrap_projection(
        adapters, reconcile, context.mcp.runtime_projection_health,
        context.telemetry.application_failures, bootstrap_timeout_seconds,
    )


def api_base_url_from_settings(settings: MCPAppSettings) -> str | None:
    private_api_base_url = settings.endpoints.private_api_base_url.strip()
    if private_api_base_url:
        return private_api_base_url
    api_base_url = settings.endpoints.api_base_url.strip()
    return api_base_url or None
