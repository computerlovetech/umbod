import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial

from fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from umbod.build_identity import UMBOD_RELEASE
from umbod.config.identity_policy import local_development_identity_enabled
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation
from umbod.core.connectors.portable.draft_validation.ports import DraftSourceValidator
from umbod.core.connectors.portable.drafts import DatabaseDraftStore, PortableConnectorDrafts
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.core.system_settings import create_system_settings_service_with_defaults
from umbod.http_metadata import HttpMetadataStarlette
from umbod.infrastructure import open_portable_draft_validator
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.mcp.administrator.authorization import current_administrator_is_authorized
from umbod.mcp.administrator.composition import register_configured_administrator_tools
from umbod.mcp.auth import MCPAuthProviderFactory
from umbod.mcp.auth.consent_screen import install_umbod_consent_screen
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_mcp_http_app
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.logging import McpAuditIdentityAdapter
from umbod.mcp.middleware import McpAuditMiddleware, McpResponseMetadataMiddleware
from umbod.mcp.middleware.protocol_metrics import McpProtocolMetricsMiddleware
from umbod.mcp.portable_draft_names import PORTABLE_DRAFT_TOOL_NAMES
from umbod.mcp.portable_drafts import PortableDraftValidationRuntime, register_portable_drafts
from umbod.mcp.settings import MCPAppSettings
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.telemetry import McpTelemetryDependencies
from umbod.mcp.tools import McpObservedToolRegistrar


_VALIDATION_CONCURRENCY = 1
_VALIDATION_DEADLINE_SECONDS = 8.0


def _build_portable_draft_validation(database: Database, validator: DraftSourceValidator) -> PortableDraftValidation:
    return PortableDraftValidation(
        PortableConnectorDrafts(DatabaseDraftStore(database)),
        validator,
        max_concurrent_validations=_VALIDATION_CONCURRENCY,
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
    database = persistence_runtime.database
    authoring_available = settings.feature_toggles.mcp_administrator_enabled and authentication is not None
    draft_validation = PortableDraftValidationRuntime(
        open_validator=partial(
            open_portable_draft_validator,
            max_processes=_VALIDATION_CONCURRENCY,
            deadline_seconds=_VALIDATION_DEADLINE_SECONDS,
        ),
        build_validation=partial(_build_portable_draft_validation, database),
        application_failures=telemetry.application_failures,
    )

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[dict[str, object]]:
        async with draft_validation.lifespan(authoring_available):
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
                sensitive_tool_names=PORTABLE_DRAFT_TOOL_NAMES if authoring_available else frozenset(),
            ),
        ],
    )
    await persistence_runtime.readiness.ensure_ready()
    registrar = McpObservedToolRegistrar(mcp, McpInvocationPublisher(signals))
    if settings.feature_toggles.mcp_administrator_enabled:
        await register_configured_administrator_tools(
            registrar, settings, runtime, persistence_runtime,
            ciphers=ConnectorCiphers.from_settings(settings.connector_security),
        )
    if authoring_available:
        register_portable_drafts(
            mcp, registrar, database,
            partial(create_system_settings_service_with_defaults, database, defaults=ConfiguredSystemSettingsDefaults(settings)),
            draft_validation,
            partial(
                current_administrator_is_authorized,
                settings.admin_authentication.membership_claim,
                settings.admin_authentication.required_membership,
            ),
            allow_local_development=local_development_identity_enabled(settings),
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
