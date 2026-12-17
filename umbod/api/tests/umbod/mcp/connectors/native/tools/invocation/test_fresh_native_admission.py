from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Optional

import pytest
from fastmcp import Client, Context, FastMCP
from fastmcp.server.auth import AccessToken as FastMCPAccessToken
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from pydantic import SecretStr

from umbod.core.capabilities.tools.refs import ConnectorToolRef
from tests.support.tool_exposure import provider_exposure
from tests.support.native_tool_states import native_tool_options
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.connectors.native.runtime.tools import ConcreteConnectorToolMapping
from umbod.core.connectors.native.tools.runtime_state import ConnectorToolRuntimeState
from umbod.core.invocation import ConnectorInvocation, DirectInvocationDecision
from umbod.core.permissions import ConnectorToolPermission, InMemoryGroupConnectorToolPermissions
from umbod.mcp.connectors.native.tools import InMemoryConnectorToolRuntimeStateStore
from tests.support.public_tools import register_public_connector_tools
from umbod.mcp.signals.channels import McpSignals
from umbod.mcp.signals.execution import SignalToolExecutionPipelineFactory
from umbod.proxies import Model
from tests.support.connector_plugins import SlackAdminConfiguration


@contextmanager
def authenticated_groups(groups: list[str]) -> Iterator[None]:
    access_token = FastMCPAccessToken(
        token="test-token", client_id="test-client", scopes=[], claims={"groups": groups},
    )
    token = auth_context_var.set(AuthenticatedUser(access_token))
    try:
        yield
    finally:
        auth_context_var.reset(token)


class FaultInjectingConfigurationStore:
    def __init__(self, store: InMemoryConnectorCurrentConfigurationStore, readable: bool) -> None:
        self._store = store
        self._readable = readable

    def fail_reads(self) -> None:
        self._readable = False

    async def get_current_configuration(self, connector_id: str) -> Optional[Model]:
        if not self._readable:
            raise RuntimeError("private-read-failure")
        return await self._store.get_current_configuration(connector_id)

    async def save_current_configuration(self, connector_id: str, configuration: Model) -> None:
        await self._store.save_current_configuration(connector_id, configuration)

    async def delete_current_configuration(self, connector_id: str) -> None:
        await self._store.delete_current_configuration(connector_id)


class MutablePublication:
    def __init__(self) -> None:
        self.published = True

    async def is_published(self, connector_id: str) -> bool:
        return self.published


class UnexpectedSignalFailure:
    def handles(self, name: str, error: BaseException) -> None:
        raise AssertionError(name) from error


class MutatingApprovalPolicy:
    def __init__(self, mutation: Callable[[], Awaitable[None]]) -> None:
        self._mutation = mutation
        self.calls = 0

    async def evaluate(self, invocation: ConnectorInvocation) -> DirectInvocationDecision:
        self.calls += 1
        await self._mutation()
        return DirectInvocationDecision()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "deferred", "codemode", "retained"])
@pytest.mark.parametrize("change", ["unpublished", "disabled", "unconfigured", "revoked", "membership", "read_failure", "unchanged"])
async def test_native_rechecks_admission_after_approval_before_any_connector_io(
    mode: str, change: str,
) -> None:
    server = FastMCP("fresh-native-admission")
    configurations = FaultInjectingConfigurationStore(
        InMemoryConnectorCurrentConfigurationStore(), readable=True,
    )
    await configurations.save_current_configuration("slack", SlackAdminConfiguration(
        workspace_name="Workspace", bot_token=SecretStr("token"), default_channel_id="channels",
    ))
    publication = MutablePublication()
    activations = InMemoryConnectorToolRuntimeStateStore()
    key = ConnectorToolRef("slack", "list_channels")
    activations.save_runtime_state(ConnectorToolRuntimeState(key=key, status="enabled"))
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",))
    permissions.replace_group_permissions(
        {"engineering": ("slack",)},
        {"engineering": (ConnectorToolPermission("slack", "list_channels"),)},
    )
    server.group_connector_tool_permissions = permissions
    groups = ["engineering"]
    invocations: list[bool] = []

    def operation() -> dict[str, bool]:
        invocations.append(True)
        return {"executed": True}

    async def mutate_during_approval() -> None:
        if change == "unpublished":
            publication.published = False
        elif change == "disabled":
            activations.save_runtime_state(ConnectorToolRuntimeState(key=key, status="disabled"))
        elif change == "unconfigured":
            await configurations.delete_current_configuration("slack")
        elif change == "revoked":
            permissions.replace_group_permissions({"engineering": ()}, {"engineering": ()})
        elif change == "read_failure":
            configurations.fail_reads()
        elif change == "membership":
            groups[:] = ["guests"]

    policy = MutatingApprovalPolicy(mutate_during_approval)
    signals = McpSignals(UnexpectedSignalFailure())
    await register_public_connector_tools(
        server,
        connector_code_execution_timeout_seconds=30.0,
        connector_registrations=[{
            "id": "slack", "display_name": "Slack", "capability_description": "Manage channels",
            "configuration_schema": SlackAdminConfiguration,
        }],
        connector_configuration_store=configurations,
        connector_publishing_store=publication,
        **native_tool_options(activations),
        connector_tool_mappings=[ConcreteConnectorToolMapping(
            "slack", "list_channels", "List channels", operation, {},
        )],
        signals=signals,
        execution_pipelines=SignalToolExecutionPipelineFactory(signals, policy),
        provider_exposure=provider_exposure("direct" if mode == "retained" else mode, "slack"),
    )
    denied = change != "unchanged"
    with authenticated_groups(groups):
        if mode == "retained":
            tool = await server.get_tool("slack_list_channels")
            async with Context(fastmcp=server):
                result = await tool.run({})
            assert bool(getattr(result, "is_error", False)) is denied
        else:
            async with Client(server) as client:
                if mode == "direct":
                    result = await client.call_tool("slack_list_channels", {}, raise_on_error=False)
                elif mode == "deferred":
                    result = await client.call_tool("execute_tool", {
                        "tool_name": "slack_list_channels", "arguments": {},
                    }, raise_on_error=False)
                else:
                    result = await client.call_tool("execute_code", {
                        "code": "slack_list_channels()",
                    }, raise_on_error=False)
                    outcome = "failure" if denied else "success"
                    assert result.structured_content["outcome"] == outcome
                    assert result.structured_content["nested_calls"][0]["outcome"] == outcome
                if mode != "codemode":
                    assert result.is_error is denied
    assert policy.calls == 1
    assert invocations == ([] if denied else [True])
    assert "private-read-failure" not in str(result)
    if mode != "codemode" and denied:
        assert "Connector invocation denied" in str(result)
