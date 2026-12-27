from tests.support.personal_renewal import UnsupportedRenewal
from tests.support.tool_exposure import provider_exposure
from tests.support.native_tool_states import enabled_native_tool_states, native_tool_options
from dataclasses import replace
from typing import cast

from umbod.logging import create_application_failure_signal
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.signals import SignalToolExecutionPipelineFactory
from tests.support.mcp_metrics import InMemoryMcpMetricsRecorder
from umbod.mcp.logging import create_default_mcp_audit_recorder

from fastmcp import FastMCP
from fastmcp.server.middleware import AuthMiddleware
from pydantic import SecretStr

from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, install_authorization
from tests.umbod.core.connectors.downstream_mcp.test_personal_tools_s3_contracts import approved_tool
from tests.umbod.mcp.connectors.downstream_mcp.personal_runtime_support import ExecutionCase, execution_case, renewal_for
from tests.umbod.mcp.connectors.downstream_mcp.test_personal_execution_pipeline import InvocationLog, provider_for
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.connectors.downstream_mcp.personal.connections import CanonicalPrincipal, PersonalConnectionKey, SetPersonalConnectionEnabled
from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import authorize_personal_grant
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalToolInventory
from umbod.core.connectors.downstream_mcp.personal.tools.service import PersonalToolDiscoveryService
from umbod.core.invocation import PermitAllConnectorInvocationPolicy
from umbod.mcp.connectors.downstream_mcp.personal_runtime import McpPersonalCallerProvider, McpPersonalToolRuntime, PersonalDiscoveryMiddleware, PersonalToolReservationMiddleware, personal_tool_permission_check
from tests.support.public_tools import register_public_connector_tools
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime
from umbod.mcp.logging import create_default_mcp_tool_invocation_log_sink
from tests.umbod.mcp.personal_caller_support import personal_settings


async def _install_bob(case: RuntimeCase) -> RuntimeCase:
    key = PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject="bob"), connector_id="personal")
    await case.bundle.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=key, enabled=True))
    grant = case.grant.model_copy(update={"key": key, "access_token": SecretStr("bob-only-token")})
    bob = replace(case, query=case.query.model_copy(update={"key": key}), grant=grant)
    await install_authorization(bob, authorize_personal_grant(grant))
    return bob


async def _discover(execution: ExecutionCase, case: RuntimeCase) -> None:
    tool = approved_tool("read").model_copy(update={"description": f"Private {case.query.key.principal.subject} description"})
    execution.transport.inventories[case.query.key] = PersonalToolInventory(tools=(tool,))
    await PersonalToolDiscoveryService(case.bundle.personal_runtime_credentials, case.bundle.personal_tool_access, execution.transport, lambda: case.query.now, renewal=UnsupportedRenewal()).discover(case.query)


async def metadata_server(case: RuntimeCase, exposure: str) -> FastMCP:
    application_failures = create_application_failure_signal()
    execution = await execution_case(case)
    await _discover(execution, case)
    await _discover(execution, await _install_bob(case))
    settings = personal_settings(namespace="trusted")
    settings = settings.model_copy(update={"mcp": settings.mcp.model_copy(update={"permission_group_claim": "groups"})})
    runtime = McpPersonalToolRuntime(McpPersonalCallerProvider(settings, FastMCP()), case.bundle.personal_tool_access, case.bundle.personal_runtime_credentials, execution.transport, lambda: case.query.now, "https://umbod.example", open_renewal=renewal_for(case))
    provider = await provider_for(replace(execution, runtime=runtime, contexts=McpPersonalCallerProvider(settings, FastMCP())), PermitAllConnectorInvocationPolicy(), InvocationLog())
    public = FastMCP("owner-metadata", middleware=[PersonalDiscoveryMiddleware(provider), AuthMiddleware(auth=personal_tool_permission_check(lambda context: True)), PersonalToolReservationMiddleware(provider)])
    public.downstream_mcp_tool_provider = provider
    if exposure == "direct":
        public.add_provider(provider)
        return public
    signals = create_mcp_signals(create_default_mcp_tool_invocation_log_sink(), InMemoryMcpMetricsRecorder(), create_default_mcp_audit_recorder("test", application_failures=application_failures), application_failures=application_failures)
    await register_public_connector_tools(
        public,
        connector_code_execution_timeout_seconds=30.0,
        signals=signals,
        execution_pipelines=SignalToolExecutionPipelineFactory(signals, PermitAllConnectorInvocationPolicy()),
        connector_registrations=[],
        connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(),
        connector_publishing_store=case.bundle.publishing,
        connector_tool_mappings=[],
        **native_tool_options(enabled_native_tool_states()),
        provider_exposure=provider_exposure(exposure, case.query.key.connector_id),
    )
    cast(ToolExposureRuntime, public.tool_exposure_runtime).add_gateway_provider(provider)
    return public
