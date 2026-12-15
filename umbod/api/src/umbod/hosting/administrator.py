import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from umbod.build_identity import UMBOD_RELEASE
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.config.identity_policy import filesystem_managed_issuer, local_development_identity_enabled
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER, CallerContext
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor, DraftAuthorRequired, require_draft_author
from umbod.core.connectors.portable.managed.exposure import PORTABLE_SHARED_TOOL_EXPOSURE_MODES
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.signals import SignalPublisher
from umbod.core.system_settings import create_system_settings_service_with_defaults
from umbod.hosting.config import validate_site_origin
from umbod.core.persistence import PersistenceRuntime
from umbod.http_metadata import HttpMetadataStarlette
from umbod.mcp.administrator.composition import AdministratorIdentityPolicy, register_administrator_tools
from umbod.mcp.auth import MCPAuthProviderFactory
from umbod.mcp.auth.consent_screen import install_umbod_consent_screen
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_mcp_http_app
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.logging import McpAuditIdentityAdapter
from umbod.mcp.middleware import McpAuditMiddleware, McpResponseMetadataMiddleware
from umbod.mcp.middleware.protocol_metrics import McpProtocolMetricsMiddleware
from umbod.mcp.portable_draft_names import PORTABLE_DRAFT_TOOL_NAMES
from umbod.mcp.portable_drafts import PortableDraftValidationRuntime
from umbod.mcp.settings import MCPAppSettings
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.telemetry import McpTelemetryDependencies


ADMINISTRATOR_SENSITIVE_TOOL_NAMES = PORTABLE_DRAFT_TOOL_NAMES | {"connector_setup_action"}


def _resolve_author(settings: MCPAppSettings, caller: CallerContext) -> AdministratorDraftAuthor:
    author = require_draft_author(caller, allow_local_development=local_development_identity_enabled(settings))
    if settings.mcp.packaged_local_mode:
        token = get_access_token()
        auth = settings.admin_authentication
        if (
            token is None or token.token == settings.mcp.test_bearer_token or not auth.simulated_admin
            or author.issuer != LOCAL_DEVELOPMENT_ISSUER or author.subject != auth.simulated_user_id
        ):
            raise DraftAuthorRequired()
    return AdministratorDraftAuthor(author)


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
    database = persistence_runtime.database
    identity = AdministratorIdentityPolicy(
        membership_claim=settings.admin_authentication.membership_claim,
        required_membership=settings.admin_authentication.required_membership,
        directory_issuer=settings.oidc.issuer_url,
        permission_group_claim=settings.mcp.permission_group_claim,
        filesystem_issuer=filesystem_managed_issuer(settings),
        resolve_author=partial(_resolve_author, settings),
    )

    def portable_execution_available() -> bool:
        return (
            settings.mcp.connector_tool_exposure_mode in PORTABLE_SHARED_TOOL_EXPOSURE_MODES
            and settings.mcp.auth_mode != "none"
        )

    return await register_administrator_tools(
        server, publisher, runtime, database,
        identity=identity, workspace_origin=validate_site_origin(settings.endpoints.site_base_url),
        draft_settings=partial(
            create_system_settings_service_with_defaults, database, defaults=ConfiguredSystemSettingsDefaults(settings),
        ),
        portable_execution_available=portable_execution_available,
        ciphers=ciphers, application_failures=application_failures,
    )


async def build_administrator_mcp(
    settings: MCPAppSettings,
    runtime: ConnectorRuntime,
    persistence_runtime: PersistenceRuntime,
    *,
    telemetry: McpTelemetryDependencies,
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

    mcp = FastMCP(
        name=f'{settings.runtime.app_name} Administrator',
        version=UMBOD_RELEASE,
        auth=authentication,
        lifespan=lifespan,
        middleware=[
            McpResponseMetadataMiddleware(),
            McpProtocolMetricsMiddleware(telemetry.metrics_recorder, time.monotonic, telemetry.application_failures),
            McpAuditMiddleware(
                recorder=telemetry.audit_recorder,
                identity_source=McpAuditIdentityAdapter(),
                exposure_mode=settings.mcp.connector_tool_exposure_mode,
                sensitive_tool_names=ADMINISTRATOR_SENSITIVE_TOOL_NAMES,
                administrator_tools_enabled=settings.feature_toggles.mcp_administrator_enabled,
            ),
        ],
    )
    await persistence_runtime.readiness.ensure_ready()
    draft_validation = await register_configured_administrator_tools(
        mcp, McpInvocationPublisher(signals), settings, runtime, persistence_runtime,
        ciphers=ConnectorCiphers.from_settings(settings.connector_security),
        application_failures=telemetry.application_failures,
    )
    return mcp


async def build_administrator_app(
    settings: MCPAppSettings,
    runtime: ConnectorRuntime,
    persistence_runtime: PersistenceRuntime,
    *,
    telemetry: McpTelemetryDependencies,
) -> Starlette:
    mcp = await build_administrator_mcp(settings, runtime, persistence_runtime, telemetry=telemetry)
    http_app = create_mcp_http_app(
        mcp, path='/mcp', stateless_http=settings.mcp.stateless_http,
        max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES,
    )

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with http_app.lifespan(http_app):
            yield

    async def health_response(_request: Request) -> JSONResponse:
        return JSONResponse({'status': 'ok'})

    return HttpMetadataStarlette(
        routes=[Route('/system/health', health_response, methods=['GET']), Mount('/', app=http_app)],
        lifespan=lifespan,
    )
