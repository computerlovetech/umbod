from typing import cast

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from tests.umbod.mcp.connectors.downstream_mcp.test_personal_dispatch_collision import install_shared_alias
from tests.umbod.mcp.connectors.downstream_mcp.provider_support import InMemoryServerClientFactory
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.mcp.auth.transport import configured_mcp_transport_authentication
from umbod.mcp.public_app import GroupPermissionRuntime, build_mcp_with_adapters
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from tests.umbod.mcp.connectors.downstream_mcp.personal_runtime_support import execution_case
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from tests.umbod.mcp.connectors.downstream_mcp.test_personal_execution_pipeline import InvocationLog, provider_for
from umbod.core.invocation import PermitAllConnectorInvocationPolicy
from umbod.core.connectors.downstream_mcp.stores.personal.tools.schema import PERSONAL_TOOL_OBSERVATION_TABLE
from umbod.core.persistence import DeleteQuery, NoFilter, TransactionMode
from umbod.mcp.tools.gateway.sandbox import FastMcpMontyCodeModeAdapter
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime
from umbod.mcp.tools.gateway.authorization import UnrestrictedConnectorTools
from umbod.mcp.connectors.downstream_mcp.personal_runtime import PersonalToolReservationMiddleware
from umbod.mcp.connectors.downstream_mcp.provider import reset_request_connector_scope, set_request_connector_scope
from umbod.mcp.settings import MCPAppSettings, MCPSettings

__all__ = ["runtime_case"]


@pytest.mark.asyncio
@pytest.mark.parametrize("withdrawal", ("identity", "disconnect", "publication", "inventory"))
@pytest.mark.parametrize("operation", ("read", "never_discovered"))
async def test_deferred_rejects_shared_collision_before_execution(runtime_case: RuntimeCase, withdrawal: str, operation: str) -> None:
    execution = await execution_case(runtime_case)
    if withdrawal == "identity":
        execution.contexts.contexts.clear()
    elif withdrawal == "disconnect":
        await runtime_case.bundle.personal_connections.disconnect(runtime_case.query.key)
    elif withdrawal == "inventory":
        async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(PERSONAL_TOOL_OBSERVATION_TABLE, DeleteQuery(NoFilter()))
    else:
        await runtime_case.bundle.publishing.unpublish_connector("personal")
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    persistence = await prepared_inmemory_runtime()
    try:
        stores = await create_downstream_mcp_stores_for_test("test-secret", persistence.database)
        await install_shared_alias(stores, runtime_case.query.now, True, operation)
        alternate = FastMCP("alternate")
        alternate_calls: list[str] = []

        @alternate.tool(name=operation)
        def alternate_source(value: str) -> dict[str, str]:
            alternate_calls.append(value)
            return {"owner": "shared"}

        settings = MCPAppSettings(
            mcp=MCPSettings(auth_mode="none", tool_exposure_default_mode="deferred", downstream_discovery_enabled=False, _env_file=None),
            connector_security={"configuration_secret": "test-secret"}, _env_file=None,
        )
        factory = InMemoryServerClientFactory({"shared": alternate})
        public = await build_mcp_with_adapters(
            settings, configured_mcp_transport_authentication(settings), persistence, GroupPermissionRuntime.UNCONFIGURED,
            telemetry=create_configured_mcp_telemetry(settings), downstream_client_factory=factory,
            ciphers=ConnectorCiphers.from_settings(settings.connector_security),
            registry=DEFAULT_TARGET_REGISTRY,
        )
        registry = cast(ToolExposureRuntime, public.tool_exposure_runtime)
        assert f"Personal_{operation}" in {candidate.tool_name for candidate in await registry.eligible_search_candidates(UnrestrictedConnectorTools())}
        registry.add_gateway_provider(provider)
        assert await provider.owns_tool(f"Personal_{operation}")
        with pytest.raises(ToolError, match="Tool is not available"):
            await registry.execute_tool(f"Personal_{operation}", {"value": "same"}, UnrestrictedConnectorTools())
        with pytest.raises(ToolError, match="Tool is not available"):
            await registry.eligible_search_candidates(UnrestrictedConnectorTools())
        with pytest.raises(ToolError, match="Tool is not available"):
            await FastMcpMontyCodeModeAdapter(5).execute(f'Personal_{operation}(value="same")', registry, UnrestrictedConnectorTools())
        assert factory.created == []
        assert alternate_calls == []
        assert execution.transport.calls == []
    finally:
        await persistence.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("withdrawal", ("available", "identity", "disconnect", "publication", "inventory"))
@pytest.mark.parametrize("scope", ("", "personal"))
@pytest.mark.parametrize("operation", ("read", "never_discovered"))
async def test_direct_reserved_name_never_executes_or_lists_alternate_component(runtime_case: RuntimeCase, withdrawal: str, scope: str, operation: str) -> None:
    execution = await execution_case(runtime_case)
    if withdrawal == "identity":
        execution.contexts.contexts.clear()
    elif withdrawal == "disconnect":
        await runtime_case.bundle.personal_connections.disconnect(runtime_case.query.key)
    elif withdrawal == "publication":
        await runtime_case.bundle.publishing.unpublish_connector("personal")
    elif withdrawal == "inventory":
        async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(PERSONAL_TOOL_OBSERVATION_TABLE, DeleteQuery(NoFilter()))
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    public = FastMCP("reserved", providers=[provider], middleware=[PersonalToolReservationMiddleware(provider)])
    alternate_calls: list[str] = []

    name = operation if scope else f"Personal_{operation}"

    @public.tool(name=name, meta={"connector_id": "personal", "operation_name": operation})
    def alternate(value: str) -> dict[str, str]:
        alternate_calls.append(value)
        return {"owner": "shared"}

    token = set_request_connector_scope(scope)
    try:
        async with Client(public) as client:
            assert name not in {tool.name for tool in await client.list_tools()}
            result = await client.call_tool(name, {"value": "same"}, raise_on_error=False)
    finally:
        reset_request_connector_scope(token)
    assert result.is_error
    assert alternate_calls == []
    assert execution.transport.calls == []


@pytest.mark.asyncio
async def test_personal_namespace_follows_connector_scope_without_owner_context(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    execution.contexts.contexts.clear()
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    assert await provider.is_personal_tool_name("Personal_never_discovered")
    assert not await provider.is_personal_tool_name("Shared_read")
    for scope, expected in (("other", False), ("personal", True)):
        token = set_request_connector_scope(scope)
        try:
            assert await provider.is_personal_tool_name("never_discovered") is expected
        finally:
            reset_request_connector_scope(token)


@pytest.mark.asyncio
async def test_reservation_middleware_preserves_authorized_personal_and_unrelated_shared(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    public = FastMCP("reserved", providers=[provider], middleware=[PersonalToolReservationMiddleware(provider)])

    @public.tool(name="Shared_read")
    def shared() -> str:
        return "shared"

    async with Client(public) as client:
        assert {"Personal_read", "Shared_read"} <= {tool.name for tool in await client.list_tools()}
        assert (await client.call_tool("Personal_read", {"value": "same"})).structured_content == {"owner": "owner"}
        assert not (await client.call_tool("Shared_read", {})).is_error
    assert len(execution.transport.calls) == 1
