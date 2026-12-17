from tests.support.personal_renewal import FixedPersonalCaller, UnsupportedRenewal
from tests.umbod.core.connectors.downstream_mcp.personal_discovery_support import read_available

from umbod.core.connectors.downstream_mcp.personal.connections import PersonalCaller, UnavailablePersonalCaller
from tests.umbod.core.connectors.downstream_mcp.personal_caller_support import captured_personal_caller
from dataclasses import dataclass

from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase
from tests.umbod.core.connectors.downstream_mcp.test_personal_tools_s3_contracts import approved_tool, enable_tool, replace_policy
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime import InMemoryPersonalMcpTransport
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalToolInventory, PersonalToolResult
from umbod.core.connectors.downstream_mcp.personal.tools import InvokePersonalTool, PersonalToolRuntime, PersonalToolRuntimeService, SavePersonalToolObservation, contract_fingerprint


@dataclass(frozen=True)
class ExecutionCase:
    case: RuntimeCase
    caller: PersonalCaller
    runtime: PersonalToolRuntime
    transport: InMemoryPersonalMcpTransport
    command: InvokePersonalTool


def runtime_for_caller(execution: ExecutionCase, caller: PersonalCaller | UnavailablePersonalCaller) -> PersonalToolRuntime:
    case = execution.case
    return PersonalToolRuntimeService(caller, case.bundle.personal_tool_access, case.bundle.personal_runtime_credentials, execution.transport, lambda: case.query.now, renewal=UnsupportedRenewal(), callers=FixedPersonalCaller(caller))


async def execution_case(case: RuntimeCase) -> ExecutionCase:
    tool = approved_tool("read")
    await replace_policy(case, (tool,))
    await enable_tool(case, "read")
    admission = await case.bundle.personal_tool_access.admit_discovery(case.query)
    await case.bundle.personal_tool_access.save_observation(SavePersonalToolObservation(query=case.query, binding=admission.binding, expected_inventory_revision=admission.inventory_revision, tools=(tool,), expires_at=admission.binding.inventory_expires_at), lambda: case.query.now)
    record = (await read_available(case.bundle, case.query))[0]
    caller = captured_personal_caller(case.query.key.principal, case.query.group_ids)
    transport = InMemoryPersonalMcpTransport()
    transport.inventories[case.query.key] = PersonalToolInventory(tools=(tool,))
    transport.results[(case.query.key, "read")] = PersonalToolResult(result={"content": [], "structuredContent": {"owner": "owner"}})
    runtime: PersonalToolRuntime = PersonalToolRuntimeService(caller, case.bundle.personal_tool_access, case.bundle.personal_runtime_credentials, transport, lambda: case.query.now, renewal=UnsupportedRenewal(), callers=FixedPersonalCaller(caller))
    command = InvokePersonalTool(identity=CapabilityIdentity(connector_kind="downstream_mcp", connector_id="personal", capability_kind="tool", capability_key="read"), inventory_revision=record.inventory_revision, fingerprint=contract_fingerprint(tool), arguments={"value": "same"})
    return ExecutionCase(case, caller, runtime, transport, command)
