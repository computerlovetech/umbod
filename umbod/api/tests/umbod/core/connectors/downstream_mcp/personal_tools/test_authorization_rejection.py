from tests.support.personal_renewal import FixedPersonalCaller, UnsupportedRenewal
from tests.umbod.core.connectors.downstream_mcp.personal_discovery_support import read_available

import pytest

from tests.umbod.core.connectors.downstream_mcp.test_personal_authorization_health import health_query
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalAuthorizationRejected, PersonalAuthorizationRequired, PersonalRuntimeTarget, PersonalRuntimeUnavailable, PersonalToolCall, PersonalToolInventory, PersonalToolResult
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_ports import PersonalMcpTransport
from umbod.core.connectors.downstream_mcp.personal.tools import PersonalToolDiscoveryService, PersonalToolRuntimeService

from .runtime_support import execution_case

__all__ = ["runtime_case"]


class FaultPersonalMcpTransport(PersonalMcpTransport):
    def __init__(self, error: PersonalRuntimeUnavailable) -> None:
        self._error = error
        self.calls: list[PersonalToolCall] = []

    async def list_tools(self, target: PersonalRuntimeTarget) -> PersonalToolInventory:
        raise self._error

    async def call_tool(self, command: PersonalToolCall) -> PersonalToolResult:
        self.calls.append(command)
        raise self._error


@pytest.mark.asyncio
@pytest.mark.parametrize("specific", [True, False])
async def test_execution_records_only_specific_admitted_rejections(runtime_case: RuntimeCase, specific: bool) -> None:
    execution = await execution_case(runtime_case)
    error = PersonalAuthorizationRejected("Personal MCP unavailable") if specific else PersonalRuntimeUnavailable("Personal MCP unavailable")
    transport = FaultPersonalMcpTransport(error)
    runtime = PersonalToolRuntimeService(execution.caller, runtime_case.bundle.personal_tool_access, runtime_case.bundle.personal_runtime_credentials, transport, lambda: runtime_case.query.now, renewal=UnsupportedRenewal(), callers=FixedPersonalCaller(execution.caller))
    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await runtime.execute(execution.command)
    assert isinstance(caught.value, PersonalAuthorizationRequired) is specific
    if specific:
        assert caught.value.reason == "rejected"
    assert len(transport.calls) == 1
    health = await runtime_case.bundle.personal_authorization_health.get(health_query(runtime_case))
    assert health.state == ("reconnect_required" if specific else "authorized")
    assert bool(await read_available(runtime_case.bundle, runtime_case.query)) is not specific
    if specific:
        with pytest.raises(PersonalAuthorizationRequired) as repeated:
            await runtime.execute(execution.command)
        assert repeated.value.reason == "rejected"
        assert len(transport.calls) == 1
        with pytest.raises(PersonalAuthorizationRequired):
            await runtime_case.store.resolve(runtime_case.query)


@pytest.mark.asyncio
@pytest.mark.parametrize("specific", [True, False])
async def test_discovery_records_only_resolved_target_rejections(runtime_case: RuntimeCase, specific: bool) -> None:
    await execution_case(runtime_case)
    error = PersonalAuthorizationRejected("Personal MCP unavailable") if specific else PersonalRuntimeUnavailable("Personal MCP unavailable")
    transport = FaultPersonalMcpTransport(error)
    discovery = PersonalToolDiscoveryService(runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access, transport, lambda: runtime_case.query.now, renewal=UnsupportedRenewal())
    with pytest.raises(PersonalRuntimeUnavailable):
        await discovery.discover(runtime_case.query)
    assert (await runtime_case.bundle.personal_authorization_health.get(health_query(runtime_case))).state == ("reconnect_required" if specific else "authorized")
    if specific:
        with pytest.raises(PersonalRuntimeUnavailable):
            await discovery.discover(runtime_case.query)
