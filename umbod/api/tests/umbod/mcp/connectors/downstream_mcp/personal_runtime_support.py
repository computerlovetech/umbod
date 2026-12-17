from tests.support.personal_renewal import UnsupportedRenewal
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import pytest

from tests.support.personal_oauth_diagnostics import RecordingOAuthFailureObserver
from tests.umbod.core.connectors.downstream_mcp.test_personal_refresh_service import AvailableInventory, ControlledRefreshProvider
from tests.umbod.core.connectors.downstream_mcp.personal_caller_support import captured_personal_caller
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshService
from dataclasses import dataclass
from umbod.core.connectors.downstream_mcp.personal.tools.models import PersonalToolDiscoveryQuery
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery

from umbod.core.connectors.downstream_mcp.personal.connections import PersonalCaller, UnavailablePersonalCaller
from umbod.mcp.connectors.downstream_mcp.personal_runtime import McpPersonalToolRuntime
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase
from tests.umbod.core.connectors.downstream_mcp.test_personal_tools_s3_contracts import approved_tool, enable_tool, replace_policy
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime import InMemoryPersonalMcpTransport
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalToolInventory, PersonalToolResult
from umbod.core.connectors.downstream_mcp.personal.tools import InvokePersonalTool, PersonalToolRuntime
from umbod.core.connectors.downstream_mcp.personal.tools.service import PersonalToolDiscoveryService


def renewal_for(case: RuntimeCase) -> Callable[[PersonalCaller], AbstractAsyncContextManager[PersonalRefreshService]]:
    @asynccontextmanager
    async def open_renewal(caller: PersonalCaller) -> AsyncIterator[PersonalRefreshService]:
        provider = ControlledRefreshProvider(lambda _: pytest.fail("Unexpected token exchange"))
        yield PersonalRefreshService(
            caller, AvailableInventory(), case.bundle.personal_refresh, provider,
            lambda: case.query.now, failures=RecordingOAuthFailureObserver(),
        )

    return open_renewal


class CurrentContext:
    def __init__(self, caller: PersonalCaller) -> None:
        self.contexts: list[PersonalCaller] = [caller]

    async def get_caller(self) -> PersonalCaller | UnavailablePersonalCaller:
        if not self.contexts:
            return UnavailablePersonalCaller(kind="unavailable")
        return self.contexts[0]


@dataclass(frozen=True)
class ExecutionCase:
    case: RuntimeCase
    contexts: CurrentContext
    runtime: PersonalToolRuntime
    transport: InMemoryPersonalMcpTransport
    command: InvokePersonalTool


async def execution_case(case: RuntimeCase) -> ExecutionCase:
    tool = approved_tool("read")
    await replace_policy(case, (tool,))
    await enable_tool(case, "read")
    contexts = CurrentContext(captured_personal_caller(case.query.key.principal, case.query.group_ids))
    transport = InMemoryPersonalMcpTransport()
    transport.inventories[case.query.key] = PersonalToolInventory(tools=(tool,))
    transport.results[(case.query.key, "read")] = PersonalToolResult(result={"content": [], "structuredContent": {"owner": "owner"}})
    await PersonalToolDiscoveryService(case.bundle.personal_runtime_credentials, case.bundle.personal_tool_access, transport, lambda: case.query.now, renewal=UnsupportedRenewal()).discover(case.query)
    runtime: PersonalToolRuntime = McpPersonalToolRuntime(contexts, case.bundle.personal_tool_access, case.bundle.personal_runtime_credentials, transport, lambda: case.query.now, "https://umbod.example", open_renewal=renewal_for(case))
    definition = await case.bundle.definitions.get(ConnectorIdQuery(connector_id="personal"))
    record = (await case.bundle.personal_tool_discovery.read_available(PersonalToolDiscoveryQuery(principal=case.query.key.principal, definitions=(definition.definition,), now=case.query.now)))[0]
    command = InvokePersonalTool(identity=CapabilityIdentity(connector_kind="downstream_mcp", connector_id="personal", capability_kind="tool", capability_key="read"), inventory_revision=record.inventory_revision, fingerprint=record.fingerprint, arguments={"value": "same"})
    return ExecutionCase(case, contexts, runtime, transport, command)
