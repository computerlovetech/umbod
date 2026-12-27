from tests.support.personal_renewal import UnsupportedRenewal
from tests.umbod.core.connectors.downstream_mcp.test_personal_tools_s3_contracts import replace_policy
from tests.support.application_failures import CapturingApplicationFailures
from umbod.core.capabilities import UnrestrictedCapabilityPermissionPolicy
from umbod.mcp.connectors.downstream_mcp.personal_discovery import PersonalDiscoveryOperations
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp.connectors.downstream_mcp.runtime import DownstreamDiscoveryStores, create_downstream_discovery_runtime
from umbod.mcp.signals import SignalToolExecutionPipelineFactory
from tests.umbod.mcp.connectors.downstream_mcp.signal_support import invocation_signals
from tests.umbod.core.connectors.downstream_mcp.personal_caller_support import captured_personal_caller
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Optional

import pytest
from fastmcp import Client, FastMCP
from fastmcp.server.auth import AuthContext
from fastmcp.tools import ToolResult

from tests.umbod.mcp.connectors.downstream_mcp.personal_runtime_support import ExecutionCase, execution_case
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.capabilities.descriptions import SystemConnectorCapabilityDescriptionOverrideStore
from umbod.core.connectors.downstream_mcp.models import DiscoveredToolWithOutputSchema
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalToolInventory, PersonalToolResult
from umbod.core.connectors.downstream_mcp.personal.tools.service import PersonalToolDiscoveryService
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, ReplaceToolCatalog
from umbod.core.connectors.downstream_mcp.personal.connections import CanonicalPrincipal, SetPersonalConnectionEnabled
from umbod.core.invocation import ConnectorInvocation, ConnectorInvocationPolicy, PermitAllConnectorInvocationPolicy
from umbod.mcp.tools.gateway.search import ConnectorToolSearchCandidate
from umbod.mcp.tools.gateway.sandbox import FailedNestedConnectorCall, FastMcpMontyCodeModeAdapter
from umbod.mcp.tools.gateway.authorization import ConnectorToolAuthorizationScope, UnrestrictedConnectorTools
from umbod.mcp.connectors.downstream_mcp import ConnectorAwareDownstreamMcpToolProvider, UnrestrictedDownstreamToolPermissionPolicy
from umbod.mcp.connectors.downstream_mcp.personal_runtime import personal_tool_permission_check
from umbod.mcp.connectors.downstream_mcp.provider import reset_request_connector_scope, set_request_connector_scope
from umbod.mcp.connectors.downstream_mcp.tool_invocation import AuthorizedPersonalTool
from umbod.mcp.signals import McpToolInvocationCompleted
from tests.support import InMemoryMcpMetricsRecorder

from tests.umbod.mcp.connectors.downstream_mcp.test_personal_oauth_guards import RejectingDownstreamFactory
from tests.umbod.mcp.connectors.downstream_mcp.provider_support import (
    RecordingInvocationPolicy,
    downstream_server,
    build_provider,
)

__all__ = ["runtime_case"]


class InvocationLog:
    def __init__(self) -> None:
        self.events: list[McpToolInvocationCompleted] = []

    def __call__(self, event: McpToolInvocationCompleted) -> None:
        self.events.append(event)


class ApprovalMutation:
    def __init__(self, mutation: Callable[[], Awaitable[None]]) -> None:
        self._mutation = mutation
        self.invocations: list[ConnectorInvocation] = []

    async def evaluate(self, invocation: ConnectorInvocation) -> None:
        self.invocations.append(invocation)
        await self._mutation()


async def provider_for(execution: ExecutionCase, policy: ConnectorInvocationPolicy, log: Callable[[McpToolInvocationCompleted], None], metrics_recorder: Optional[InMemoryMcpMetricsRecorder]=None) -> ConnectorAwareDownstreamMcpToolProvider:
    stores = execution.case.bundle
    signals = invocation_signals(metrics_recorder or InMemoryMcpMetricsRecorder(), log)
    discovery_runtime = create_downstream_discovery_runtime(DownstreamDiscoveryStores(personal_policies=stores.personal_tool_policies, definitions=stores.definitions, credentials=stores.credentials, catalogs=stores.catalogs, publishing=stores.publishing, activations=stores.activations, descriptions=SystemConnectorCapabilityDescriptionOverrideStore()), CapturingApplicationFailures())
    await discovery_runtime.reconcile()
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",))
    for group in execution.case.query.group_ids:
        permissions.grant_connector(group, "personal")
        for tool in execution.transport.inventories[execution.case.query.key].tools:
            permissions.grant_tool(group, "personal", tool.identity.downstream_name)
    personal_discovery = PersonalDiscoveryOperations(discovery_runtime, execution.contexts, stores.personal_tool_discovery, permissions, lambda: execution.case.query.now, UnrestrictedDownstreamToolPermissionPolicy())
    return ConnectorAwareDownstreamMcpToolProvider(discovery_runtime=discovery_runtime, personal_discovery=personal_discovery, definitions=stores.definitions, credentials=stores.credentials, catalogs=stores.catalogs, publishing=stores.publishing, activations=stores.activations, client_factory=RejectingDownstreamFactory(), execution_permissions=UnrestrictedCapabilityPermissionPolicy(), connector_scope="", signals=signals, execution_pipelines=SignalToolExecutionPipelineFactory(signals, policy), personal_runtime=execution.runtime, reserved_tool_names=frozenset())


@pytest.mark.asyncio
@pytest.mark.parametrize("connector_scope", ("", "personal"))
async def test_listing_personal_tools_does_not_expose_metric_identities(runtime_case: RuntimeCase, connector_scope: str) -> None:
    execution = await execution_case(runtime_case)
    metrics = InMemoryMcpMetricsRecorder()
    log = InvocationLog()
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), log, metrics)
    await provider.downstream_capability_projection()
    assert metrics.metric_samples() == ()
    token = set_request_connector_scope(connector_scope)
    try:
        tools = await provider.list_tools()
    finally:
        reset_request_connector_scope(token)
    assert [tool.name for tool in tools] == ["read" if connector_scope else "Personal_read"]
    assert metrics.metric_samples() == ()
    assert execution.transport.calls == []
    assert log.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("connector_scope", ("", "personal"))
async def test_personal_invocation_initializes_only_invoked_metric_identity(runtime_case: RuntimeCase, connector_scope: str) -> None:
    execution = await execution_case(runtime_case)
    metrics = InMemoryMcpMetricsRecorder()
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog(), metrics)
    token = set_request_connector_scope(connector_scope)
    tool_name = "read" if connector_scope else "Personal_read"
    try:
        result = await provider.execute_tool(tool_name, {"value": "same"})
    finally:
        reset_request_connector_scope(token)
    assert result.is_error is False
    samples = metrics.metric_samples()
    assert {sample.labels["tool_name"] for sample in samples} == {tool_name}
    assert {sample.labels["connector_name"] for sample in samples} == {"personal"}
    assert {sample.value for sample in samples if sample.labels["outcome"] == "success"} == {1}
    assert {sample.value for sample in samples if sample.labels["outcome"] == "failure"} == {0}


class ProviderGateway:
    def __init__(self, provider: ConnectorAwareDownstreamMcpToolProvider) -> None:
        self.build_provider = provider

    async def gateway_candidates(self, authorization_scope: ConnectorToolAuthorizationScope, *, route: str) -> list[ConnectorToolSearchCandidate]:
        return await self.build_provider.eligible_search_candidates()

    async def execute_gateway_tool(self, tool_name: str, arguments: Mapping[str, Any], authorization_scope: ConnectorToolAuthorizationScope, *, route: str) -> ToolResult:
        return await self.build_provider.execute_tool(tool_name, arguments)


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ("direct", "deferred", "codemode"))
@pytest.mark.parametrize("is_error", (False, True), ids=("success", "downstream_validation_error"))
async def test_personal_exposure_modes_preserve_downstream_outcome_and_telemetry(runtime_case: RuntimeCase, exposure: str, is_error: bool) -> None:
    execution = await execution_case(runtime_case)
    log = InvocationLog()
    message = "The account's time limit exceeded its daily quota. Use a different account." if is_error else "unchanged"
    payload = {"content": [{"type": "text", "text": message}], "structuredContent": {"owner": "owner"}, "_meta": {"vendor": {"trace": ["unchanged"]}}, "isError": is_error}
    execution.transport.results[(runtime_case.query.key, "read")] = PersonalToolResult(result=payload)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), log)
    public = FastMCP("personal", providers=[provider])
    if exposure == "deferred":
        @public.tool(name="execute_personal")
        async def execute_personal() -> ToolResult:
            return await provider.execute_tool("Personal_read", {"value": "same"})
    async with Client(public) as client:
        if exposure == "codemode":
            result = await FastMcpMontyCodeModeAdapter(5).execute('Personal_read(value="same")', ProviderGateway(provider), UnrestrictedConnectorTools())
            if is_error:
                assert result.outcome == "failure"
                call = result.nested_calls[0]
                assert isinstance(call, FailedNestedConnectorCall)
                assert call.error == message
            else:
                assert result.outcome == "success"
                assert result.final_value == {"owner": "owner"}
        else:
            result = await client.call_tool_mcp("execute_personal" if exposure == "deferred" else "Personal_read", {} if exposure == "deferred" else {"value": "same"})
            assert result.is_error is is_error
            assert result.structured_content == payload["structuredContent"]
            assert result.content[0].text == message
            assert result.meta["vendor"] == payload["_meta"]["vendor"]
    assert len(execution.transport.calls) == 1
    assert len(log.events) == 1
    assert "owner-token" not in str(log.events)
    assert await provider.owns_tool("Personal_read")
    assert await provider.is_eligible("personal", "read")


@pytest.mark.asyncio
async def test_personal_error_preserves_non_object_structured_content(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    message = "Use an active account."
    details = [{"field": "value", "reason": "inactive_account"}]
    execution.transport.results[(runtime_case.query.key, "read")] = PersonalToolResult(result={
        "content": [{"type": "text", "text": message}], "structuredContent": details, "isError": True,
    })
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())

    result = await provider.execute_tool("Personal_read", {"value": "same"})

    assert result.is_error
    assert result.content[0].text == message
    assert result.structured_content == details


@pytest.mark.asyncio
@pytest.mark.parametrize("output_schema_present", (False, True))
async def test_shared_and_personal_listing_preserve_same_descriptor_without_trusting_metadata(runtime_case: RuntimeCase, output_schema_present: bool) -> None:
    execution = await execution_case(runtime_case)
    tool = execution.transport.inventories[runtime_case.query.key].tools[0].model_copy(update={
        "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
        "meta": {"connector_id": "untrusted", "operation_name": "untrusted", "vendor": {"nested": ["preserved"]}, "fastmcp": {"tags": ["catalog-tag"]}},
        "annotations": {"readOnlyHint": True},
        "icons": ({"src": "https://example.test/icon.png", "mimeType": "image/png"},),
        "execution": {"taskSupport": "optional"},
    })
    if output_schema_present:
        tool = DiscoveredToolWithOutputSchema(**tool.model_dump(exclude={"output_schema_status"}), output_schema={})
    execution.transport.inventories[runtime_case.query.key] = PersonalToolInventory(tools=(tool,))
    await PersonalToolDiscoveryService(runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access, execution.transport, lambda: runtime_case.query.now, renewal=UnsupportedRenewal()).discover(runtime_case.query)
    await replace_policy(runtime_case, (tool,))
    personal_policy = RecordingInvocationPolicy([])
    personal = await provider_for(execution, personal_policy, InvocationLog())
    shared_policy = RecordingInvocationPolicy([])
    shared, factory, _, _, catalogs = await build_provider({"weather": downstream_server()}, invocation_policy=shared_policy)
    snapshot = (await catalogs.get(ConnectorIdQuery(connector_id="weather"))).snapshot
    shared_tool = tool.model_copy(update={"identity": tool.identity.model_copy(update={"connector_id": "weather", "downstream_name": "forecast"})})
    await catalogs.replace(ReplaceToolCatalog(snapshot=snapshot.model_copy(update={"tools": (shared_tool,)})))
    await shared.reconcile_runtime()
    async with Client(FastMCP("shared", providers=[shared])) as client:
        shared_descriptor = (await client.list_tools())[0].model_dump(mode="json", exclude={"name"})
        assert factory.created == []
        assert not (await client.call_tool_mcp("weather_forecast", {"city": "same"})).is_error
    async with Client(FastMCP("personal", providers=[personal])) as client:
        personal_descriptor = (await client.list_tools())[0].model_dump(mode="json", exclude={"name"})
        assert not (await client.call_tool_mcp("Personal_read", {"city": "same"})).is_error
    assert personal_descriptor == shared_descriptor
    assert personal_descriptor["meta"]["vendor"] == {"nested": ["preserved"]}
    assert personal_descriptor["meta"]["connector_id"] == "untrusted"
    assert personal_descriptor["meta"]["operation_name"] == "untrusted"
    assert personal_descriptor["meta"]["fastmcp"]["tags"] == ["catalog-tag"]
    assert personal_descriptor["output_schema"] == ({} if output_schema_present else None)
    assert [(item.connector_id, item.operation_name) for item in personal_policy.invocations] == [("personal", "read")]
    assert [(item.connector_id, item.operation_name) for item in shared_policy.invocations] == [("weather", "forecast")]


@pytest.mark.asyncio
async def test_held_personal_tool_resolves_new_owner_after_approval(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)

    async def switch_owner() -> None:
        execution.contexts.contexts[:] = [captured_personal_caller(CanonicalPrincipal(namespace="trusted", subject="other"), ("team",))]

    policy = ApprovalMutation(switch_owner)
    provider = await provider_for(execution, policy, InvocationLog())
    held = await provider.get_tool("Personal_read")
    assert isinstance(held, AuthorizedPersonalTool)
    result = await held.run({"value": "same"})
    assert result.is_error
    assert len(policy.invocations) == 1
    assert execution.transport.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ("disable", "disconnect", "publication", "connector_grant", "tool_grant", "activation", "policy", "membership"))
async def test_authority_withdrawn_during_approval_prevents_call(runtime_case: RuntimeCase, revocation: str) -> None:
    execution = await execution_case(runtime_case)

    async def revoke() -> None:
        if revocation == "disable":
            await runtime_case.bundle.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=runtime_case.query.key, enabled=False))
        elif revocation == "disconnect":
            await runtime_case.bundle.personal_connections.disconnect(runtime_case.query.key)
        elif revocation == "publication":
            await runtime_case.bundle.publishing.unpublish_connector("personal")
        elif revocation == "membership":
            execution.contexts.contexts[:] = [captured_personal_caller(runtime_case.query.key.principal, ())]
        elif revocation == "activation":
            await runtime_case.bundle.activations.set_status(CapabilityRef("downstream_mcp", "personal", "tool", "read"), ActivationStatus.DISABLED)
        elif revocation == "policy":
            await replace_policy(runtime_case, ())
        else:
            from umbod.core.permissions.stores.schema import CAPABILITY_PERMISSION_TABLE, CONNECTOR_PERMISSION_TABLE
            from umbod.core.persistence import DeleteQuery, NoFilter, TransactionMode
            async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                table = CONNECTOR_PERMISSION_TABLE if revocation == "connector_grant" else CAPABILITY_PERMISSION_TABLE
                await session.delete(table, DeleteQuery(NoFilter()))

    policy = ApprovalMutation(revoke)
    held = await (await provider_for(execution, policy, InvocationLog())).get_tool("Personal_read")
    result = await held.run({"value": "same"})
    assert result.is_error
    assert execution.transport.calls == []


@pytest.mark.asyncio
async def test_authoritative_component_type_ignores_cached_allow_and_deny(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    held = await provider.get_tool("Personal_read")
    clone = held.model_copy()
    assert isinstance(clone, AuthorizedPersonalTool)
    assert await personal_tool_permission_check(lambda context: False)(AuthContext(token=None, component=clone))
    await runtime_case.bundle.personal_connections.disconnect(runtime_case.query.key)
    assert not await personal_tool_permission_check(lambda context: True)(AuthContext(token=None, component=clone))


@pytest.mark.asyncio
async def test_connector_scope_prevents_personal_cross_connector_dispatch(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    held = await provider.get_tool("Personal_read")
    assert isinstance(held, AuthorizedPersonalTool)
    token = set_request_connector_scope("other")
    try:
        assert not await held.is_authorized()
        assert (await held.run({"value": "same"})).is_error
        assert execution.transport.calls == []
        assert await provider.list_tools() == []
        assert await provider.eligible_search_candidates() == []
        assert not await provider.owns_tool("Personal_read")
        assert not await provider.is_eligible("personal", "read")
        with pytest.raises(Exception, match="not available"):
            await provider.execute_tool("Personal_read", {"value": "same"})
    finally:
        reset_request_connector_scope(token)
    token = set_request_connector_scope("personal")
    try:
        assert [tool.name for tool in await provider.list_tools()] == ["read"]
        assert await provider.owns_tool("read")
        assert (await provider.execute_tool("read", {"value": "same"})).structured_content == {"owner": "owner"}
    finally:
        reset_request_connector_scope(token)
