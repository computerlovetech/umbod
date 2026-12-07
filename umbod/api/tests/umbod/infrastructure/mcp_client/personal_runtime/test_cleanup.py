import anyio
import httpcore2
import pytest
from mcp import types

from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import (
    PersonalRuntimeLimits,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
)
from umbod.core.invocation.diagnostics import DownstreamHttpResponse
from umbod.infrastructure.mcp_client.client import FastMcpClient

from .conftest import ScriptedNetwork, ScriptedResolver, make_transport


@pytest.fixture
def failing_sdk_cleanup(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    original_client_close = FastMcpClient.close
    original_pool_close = httpcore2.AsyncConnectionPool.aclose
    outcomes: list[str] = []

    async def failing_client_close(client: FastMcpClient) -> None:
        await original_client_close(client)
        outcomes.append("sdk_close_failed")
        raise RuntimeError("SDK cleanup failure sentinel")

    async def observed_pool_close(pool: httpcore2.AsyncConnectionPool) -> None:
        await original_pool_close(pool)
        if outcomes:
            outcomes.append("pool_closed")

    monkeypatch.setattr(FastMcpClient, "close", failing_client_close)
    monkeypatch.setattr(httpcore2.AsyncConnectionPool, "aclose", observed_pool_close)
    return outcomes


@pytest.mark.asyncio
async def test_bridge_cleanup_runs_even_when_sdk_client_close_raises(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
    failing_sdk_cleanup: list[str],
) -> None:
    network.session = True
    transport = make_transport(limits, network, ScriptedResolver())
    with pytest.raises(PersonalRuntimeUnavailable, match="^Personal MCP unavailable$") as caught:
        await transport.list_tools(target)
    assert caught.value.diagnostic.reason == "runtime_failure"
    assert failing_sdk_cleanup == ["sdk_close_failed", "pool_closed"]


@pytest.mark.asyncio
async def test_sdk_cleanup_failure_preserves_the_primary_http_rejection(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
    failing_sdk_cleanup: list[str],
) -> None:
    network.status = 503
    transport = make_transport(limits, network, ScriptedResolver())
    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await transport.list_tools(target)
    assert caught.value.diagnostic.reason == "http_rejected"
    assert caught.value.diagnostic.downstream_response == DownstreamHttpResponse(status_code=503)
    assert failing_sdk_cleanup == ["sdk_close_failed", "pool_closed"]


@pytest.mark.asyncio
async def test_sdk_cleanup_failure_preserves_caller_cancellation(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
    failing_sdk_cleanup: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller_scope = anyio.CancelScope()
    original_list = FastMcpClient.list_tools_first_page

    async def cancel_during_listing(client: FastMcpClient) -> types.ListToolsResult:
        caller_scope.cancel()
        return await original_list(client)

    monkeypatch.setattr(FastMcpClient, "list_tools_first_page", cancel_during_listing)
    transport = make_transport(limits, network, ScriptedResolver())
    with caller_scope:
        await transport.list_tools(target)
    assert caller_scope.cancelled_caught
    assert failing_sdk_cleanup == ["sdk_close_failed", "pool_closed"]
