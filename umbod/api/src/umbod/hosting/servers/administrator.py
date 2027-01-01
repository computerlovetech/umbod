import secrets
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial

from fastmcp import Context, FastMCP
from fastmcp.server.auth.oauth_proxy import OAuthProxy
from fastmcp.server.dependencies import get_access_token, get_http_request
from joserfc.errors import JoseError
from mcp.server.request_state import RequestStateSecurity
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import Receive, Scope, Send

from umbod.build_identity import UMBOD_RELEASE
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.config.group_membership import ConfiguredGroupMembershipSource
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.config.identity_policy import filesystem_managed_issuer, local_mcp_simulation_enabled
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.callers import LOCAL_SIMULATION_ISSUER, AuthenticationProvenance, CallerContext
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.factory import configured_personal_oauth_setup_provider
from umbod.core.connectors.downstream_mcp.adapters.settings import downstream_mcp_infrastructure_settings_from_app_config
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DraftAuthorRequired, require_draft_author
from umbod.core.connectors.sdk.managed.exposure import supports_sdk_capabilities
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.signals import SignalPublisher
from umbod.core.skills.github_app_store import DatabaseGitHubAppConnections
from umbod.infrastructure import create_github_app_private_key_store, open_github_skill_reader, personal_callback_policy
from umbod.core.system_settings import create_system_settings_service_with_defaults
from umbod.hosting import review_host
from umbod.review_descriptors import ReviewDescriptor
from umbod.hosting.config import validate_site_origin
from umbod.core.persistence import PersistenceRuntime
from umbod.http_metadata import HttpMetadataStarlette
from umbod.core.connectors.downstream_mcp.stores.personal.tools.catalogue import import_personal_tool_catalogue
from umbod.mcp.administrator.composition import AdministratorIdentityPolicy, register_administrator_tools
from umbod.mcp.administrator.gateway import administrator_exposure, mount_administrator_gateways
from umbod.mcp.administrator.review_delivery import ReviewDelivery
from umbod.mcp.auth import MCPAuthProviderFactory
from umbod.mcp.auth.agent_tokens import effective_oauth_provider
from umbod.mcp.auth.caller import authentication_provenance_for_token
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware, MessageGrantReader
from umbod.mcp.connectors.client_notifications import install_tool_list_changed_notifier
from umbod.mcp.messaging import RuntimeProjectionHealth
from umbod.mcp.messaging.lifecycle import (
    INITIAL_RUNTIME_STATE_SYNC_TIMEOUT_SECONDS, bootstrap_projection, projection_adapters, start_projection,
)
from umbod.mcp.tools.gateway.composition import install_tool_exposure
from umbod.mcp.tools.registry import McpToolRegistry
from umbod.mcp.auth.consent_screen import install_umbod_consent_screen
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_observed_mcp_http_app
from umbod.mcp.logging.disconnect import create_disconnect_signal
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.logging import McpAuditIdentityAdapter
from umbod.mcp.middleware import McpAuditMiddleware, McpResponseMetadataMiddleware
from umbod.mcp.middleware.protocol_metrics import McpProtocolMetricsMiddleware
from umbod.mcp.sdk_draft_names import SDK_DRAFT_TOOL_NAMES
from umbod.mcp.sdk_drafts import SdkDraftValidationRuntime
from umbod.mcp.settings import MCPAppSettings
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.telemetry import McpTelemetryDependencies


ADMINISTRATOR_SENSITIVE_TOOL_NAMES = SDK_DRAFT_TOOL_NAMES | {"connector_setup_action"}


def _proxy_client_id(proxy: OAuthProxy) -> str:
    try:
        headers = get_http_request().headers.getlist("authorization")
        if len(headers) != 1:
            return ""
        scheme, _, bearer = headers[0].partition(" ")
        if scheme.lower() != "bearer" or not bearer:
            return ""
        payload = proxy.jwt_issuer.verify_token(bearer)
    except (JoseError, ValueError, RuntimeError):
        return ""
    client = payload.get("client_id")
    return client if isinstance(client, str) and client.strip() else ""


def _client_id(context: Context) -> str:
    token = get_access_token()
    auth = context.fastmcp.auth
    provider = effective_oauth_provider(auth, token)
    if token is None or provider is None:
        return ""
    if isinstance(provider, OAuthProxy):
        return _proxy_client_id(provider)
    if authentication_provenance_for_token(auth, token) in {
        AuthenticationProvenance.LOCAL_TEST, AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED,
    }:
        return token.client_id if token.client_id.strip() else ""
    return ""


def _trusted_downstream_host(context: Context, trusted: tuple[str, ...]) -> bool:
    token = get_access_token()
    auth = context.fastmcp.auth
    if authentication_provenance_for_token(auth, token) is not AuthenticationProvenance.UPSTREAM_VERIFIED:
        return False
    proxy = effective_oauth_provider(auth, token)
    if not isinstance(proxy, OAuthProxy):
        return False
    client = _proxy_client_id(proxy)
    return bool(client) and client in trusted and client != proxy._upstream_client_id


def _browser_available(descriptor: ReviewDescriptor) -> bool:
    return review_host.browser_html(descriptor) is not None


def _resolve_author(settings: MCPAppSettings, server: FastMCP, caller: CallerContext) -> AdministratorDraftAuthor:
    author = require_draft_author(caller, allow_local_simulation=local_mcp_simulation_enabled(settings))
    if author.issuer == LOCAL_SIMULATION_ISSUER:
        token = get_access_token()
        auth = settings.admin_authentication
        if (
            type(server.auth) is not SingleTestUserOAuthProvider or token is None or not token.token
            or not server.auth.is_local_session(token, settings.mcp.test_bearer_token)
            or not auth.simulated_admin or author.subject != auth.simulated_user_id
        ):
            raise DraftAuthorRequired()
    return AdministratorDraftAuthor(author)


async def register_configured_administrator_tools(
    server: FastMCP,
    publisher: McpInvocationPublisher,
    settings: MCPAppSettings,
    persistence_runtime: PersistenceRuntime,
    *,
    registry: GrantTargetRegistry,
    ciphers: ConnectorCiphers,
    application_failures: SignalPublisher[ApplicationFailure],
) -> SdkDraftValidationRuntime | None:
    if not settings.feature_toggles.mcp_administrator_enabled:
        return None
    database = persistence_runtime.database
    identity = AdministratorIdentityPolicy(
        membership_claim=settings.admin_authentication.membership_claim,
        required_membership=settings.admin_authentication.required_membership,
        directory_issuer=settings.oidc.issuer_url,
        permission_group_claim=settings.mcp.permission_group_claim,
        filesystem_issuer=filesystem_managed_issuer(settings),
        resolve_author=partial(_resolve_author, settings, server),
    )

    def sdk_execution_available() -> bool:
        return supports_sdk_capabilities(settings.mcp.auth_mode)

    storage = settings.oauth_storage
    connections = DatabaseGitHubAppConnections(database, create_github_app_private_key_store(storage.directory, storage.encryption_key))
    origin = validate_site_origin(settings.endpoints.site_base_url)
    return await register_administrator_tools(
        server, publisher, database,
        list_github_app_connections=connections.list_connections,
        open_skill_reader=partial(open_github_skill_reader, connections),
        personal_connections=settings.personal_connections,
        setup_provider=partial(
            configured_personal_oauth_setup_provider, personal_callback_policy(settings),
            require_public_ip=settings.mcp.require_public_ip,
        ),
        downstream_settings=downstream_mcp_infrastructure_settings_from_app_config(settings),
        require_public_ip=settings.mcp.require_public_ip,
        tool_exposure_default_mode=settings.mcp.tool_exposure_default_mode,
        personal_oauth_redirect_uri=settings.endpoints.api_base_url.rstrip("/") + "/api/oauth/downstream-mcp/callback",
        identity=identity, workspace_origin=origin, registry=registry,
        create_delivery=partial(
            ReviewDelivery,
            workspace_origin=origin, trusted_app_client_ids=settings.mcp_administrator.trusted_app_client_ids,
            host_verified=_trusted_downstream_host, browser_available=_browser_available, client_id=_client_id,
        ),
        draft_settings=partial(
            create_system_settings_service_with_defaults, database, defaults=ConfiguredSystemSettingsDefaults(settings),
        ),
        sdk_execution_available=sdk_execution_available,
        ciphers=ciphers, application_failures=application_failures,
    )


async def build_administrator_mcp(
    settings: MCPAppSettings,
    persistence_runtime: PersistenceRuntime,
    *,
    telemetry: McpTelemetryDependencies,
    registry: GrantTargetRegistry,
) -> FastMCP:
    install_umbod_consent_screen()
    signals = create_mcp_signals(
        telemetry.invocation_log_sink, telemetry.metrics_recorder,
        telemetry.audit_recorder, telemetry.application_failures,
    )
    authentication = MCPAuthProviderFactory().create_for_base_url(settings, settings.mcp_administrator.base_url)

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[dict[str, object]]:
        if draft_validation is None:
            yield {}
            return
        async with draft_validation.lifespan(authentication is not None):
            yield {}

    approval_state_key = settings.connector_security.approval_state_key
    if not approval_state_key:
        if settings.admin_authentication.environment == "production":
            raise ValueError("Connector approval state key is required in production")
        approval_state_key = secrets.token_urlsafe(48)
    mcp = FastMCP(
        name=f'{settings.runtime.app_name} Administrator',
        version=UMBOD_RELEASE,
        auth=authentication,
        lifespan=lifespan,
        request_state_security=RequestStateSecurity(
            keys=[approval_state_key], ttl=300.0, audience=f"{settings.runtime.app_name}:administrator-approval",
        ),
        middleware=[
            McpResponseMetadataMiddleware(),
            McpProtocolMetricsMiddleware(telemetry.metrics_recorder, time.monotonic, telemetry.application_failures),
            McpAuditMiddleware(
                recorder=telemetry.audit_recorder,
                identity_source=McpAuditIdentityAdapter(),
                exposure_mode="provider",
                sensitive_tool_names=ADMINISTRATOR_SENSITIVE_TOOL_NAMES,
                administrator_tools_enabled=settings.feature_toggles.mcp_administrator_enabled,
            ),
        ],
    )
    await persistence_runtime.readiness.ensure_ready()
    ciphers = ConnectorCiphers.from_settings(settings.connector_security)
    await import_personal_tool_catalogue(persistence_runtime.database, ciphers.downstream_mcp)
    publisher = McpInvocationPublisher(signals)
    draft_validation = await register_configured_administrator_tools(
        mcp, publisher, settings, persistence_runtime,
        ciphers=ciphers, registry=registry,
        application_failures=telemetry.application_failures,
    )
    if draft_validation is not None:
        database = persistence_runtime.database
        mcp.permission_group_claim = settings.mcp.permission_group_claim
        snapshots = McpCallerSnapshotMiddleware(
            mcp, ConfiguredGroupMembershipSource(settings, database),
            MessageGrantReader(database, registry),
        )
        mcp.caller_snapshot_middleware = snapshots
        mcp.middleware.insert(0, snapshots)
        exposure = install_tool_exposure(
            mcp, publisher, await administrator_exposure(database, settings.mcp.tool_exposure_default_mode),
            connector_mode="direct",
            timeout_seconds=settings.mcp.connector_code_execution_timeout_seconds,
        )
        mount_administrator_gateways(McpToolRegistry(mcp), exposure)
    return mcp


async def build_administrator_app(
    settings: MCPAppSettings,
    persistence_runtime: PersistenceRuntime,
    *,
    telemetry: McpTelemetryDependencies,
    api_base_url: str,
    registry: GrantTargetRegistry,
) -> Starlette:
    mcp = await build_administrator_mcp(settings, persistence_runtime, telemetry=telemetry, registry=registry)
    notifier = install_tool_list_changed_notifier(mcp)
    health = RuntimeProjectionHealth()
    http_app = create_observed_mcp_http_app(
        mcp, path='/mcp',
        max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES,
        disconnects=create_disconnect_signal(telemetry.application_failures),
    )

    async def reconcile() -> None:
        policies = await administrator_exposure(persistence_runtime.database, settings.mcp.tool_exposure_default_mode)
        mcp.tool_exposure_runtime.replace_exposure(policies)
        notifier.notify_tool_list_changed()

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            stack.push_async_callback(notifier.stop)
            await stack.enter_async_context(http_app.lifespan(http_app))
            if settings.feature_toggles.mcp_administrator_enabled:
                adapters = projection_adapters(
                    stack, settings.mcp.messaging_transport, api_base_url, persistence_runtime.database,
                )
                synchronizer = await bootstrap_projection(
                    adapters, reconcile, health, telemetry.application_failures, INITIAL_RUNTIME_STATE_SYNC_TIMEOUT_SECONDS,
                )
                start_projection(stack, synchronizer)
            else:
                health.ready = True
            yield

    async def synchronized_mcp(scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("path", "").startswith("/mcp") and not health.ready:
            await JSONResponse({"detail": "Runtime synchronization unavailable"}, status_code=503)(scope, receive, send)
            return
        await http_app(scope, receive, send)

    async def health_response(_request: Request) -> JSONResponse:
        if not health.ready:
            return JSONResponse({'status': 'unavailable'}, status_code=503)
        return JSONResponse({'status': 'ok'})

    return HttpMetadataStarlette(
        routes=[Route('/system/health', health_response, methods=['GET']), Mount('/', app=synchronized_mcp)],
        lifespan=lifespan,
    )
