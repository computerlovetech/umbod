from collections.abc import Callable
from typing import Unpack

import anyio
import httpcore2
import httpx2
import pytest
from mcp import types

from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import (
    PersonalRuntimeLimits,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
)
from umbod.core.invocation.diagnostics import DownstreamHttpResponse
from umbod.core.invocation.failure_evidence import (
    InvocationExceptionEvidence,
    current_invocation_failure,
    invocation_failure_scope,
)
from umbod.infrastructure.mcp_client.client import create_personal_mcp_client
from umbod.infrastructure.mcp_client.personal_transport import PersonalPoolOptions
from umbod.infrastructure.mcp_client.ports import DownstreamMcpClient

from .conftest import ScriptedNetwork, ScriptedResolver, make_transport


class CleanupRecorder:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.outcomes: list[str] = []
        self._monkeypatch = monkeypatch

    def make_client(
        self, endpoint_url: str, http_client_factory: Callable[..., httpx2.AsyncClient], budget: float
    ) -> DownstreamMcpClient:
        client = create_personal_mcp_client(endpoint_url, http_client_factory, budget)
        close = client.close

        async def fail_after_sdk_close() -> None:
            await close()
            self.outcomes.append("sdk_close_failed")
            raise RuntimeError("SDK cleanup failure sentinel")

        self._monkeypatch.setattr(client, "close", fail_after_sdk_close)
        return client

    def make_pool(self, **options: Unpack[PersonalPoolOptions]) -> httpcore2.AsyncConnectionPool:
        pool = httpcore2.AsyncConnectionPool(**options)
        close = pool.aclose

        async def record_pool_close() -> None:
            await close()
            self.outcomes.append("pool_closed")

        self._monkeypatch.setattr(pool, "aclose", record_pool_close)
        return pool


@pytest.fixture
def cleanup(monkeypatch: pytest.MonkeyPatch) -> CleanupRecorder:
    return CleanupRecorder(monkeypatch)


@pytest.mark.asyncio
async def test_bridge_cleanup_runs_even_when_sdk_client_close_raises(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
    cleanup: CleanupRecorder,
) -> None:
    network.session = True
    transport = make_transport(
        limits, network, ScriptedResolver(), client_factory=cleanup.make_client, pool_factory=cleanup.make_pool,
    )
    with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal MCP unavailable$") as caught:
        await transport.list_tools(target)
    assert caught.value.diagnostic.reason == "runtime_failure"
    assert cleanup.outcomes[-2:] == ["sdk_close_failed", "pool_closed"]


@pytest.mark.asyncio
async def test_sdk_cleanup_failure_preserves_the_primary_http_rejection(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
    cleanup: CleanupRecorder,
) -> None:
    network.status = 503
    transport = make_transport(
        limits, network, ScriptedResolver(), client_factory=cleanup.make_client, pool_factory=cleanup.make_pool,
    )
    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await transport.list_tools(target)
    assert caught.value.diagnostic.reason == "http_rejected"
    assert caught.value.diagnostic.downstream_response == DownstreamHttpResponse(status_code=503)
    assert [body.get("method") for _, _, body in network.requests] == ["initialize"]
    assert cleanup.outcomes[-2:] == ["sdk_close_failed", "pool_closed"]


@pytest.mark.asyncio
async def test_sdk_cleanup_failure_preserves_caller_cancellation(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
    cleanup: CleanupRecorder, monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller_scope = anyio.CancelScope()
    listing_started = anyio.Event()

    async def cancel_after_listing_starts() -> None:
        await listing_started.wait()
        caller_scope.cancel()

    async def wait_for_cancellation() -> types.ListToolsResult:
        listing_started.set()
        await anyio.sleep_forever()
        raise AssertionError("Expected caller cancellation")

    def make_client(
        endpoint_url: str, http_client_factory: Callable[..., httpx2.AsyncClient], budget: float
    ) -> DownstreamMcpClient:
        client = cleanup.make_client(endpoint_url, http_client_factory, budget)
        monkeypatch.setattr(client, "list_tools_first_page", wait_for_cancellation)
        return client

    transport = make_transport(limits, network, ScriptedResolver(), client_factory=make_client, pool_factory=cleanup.make_pool)
    with anyio.fail_after(2):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(cancel_after_listing_starts)
            with caller_scope:
                await transport.list_tools(target)
    assert caller_scope.cancelled_caught
    assert cleanup.outcomes[-2:] == ["sdk_close_failed", "pool_closed"]


@pytest.mark.asyncio
async def test_failed_client_creation_closes_pool_without_masking_the_failure(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
) -> None:
    outcomes: list[str] = []

    class FailingPool(httpcore2.AsyncConnectionPool):
        async def aclose(self) -> None:
            await super().aclose()
            outcomes.append("pool_close_failed")
            raise httpcore2.ConnectError("Pool cleanup failure sentinel")

    def fail_client_creation(
        endpoint_url: str, http_client_factory: Callable[..., httpx2.AsyncClient], budget: float
    ) -> DownstreamMcpClient:
        outcomes.append("client_creation_failed")
        raise RuntimeError("Client creation failure sentinel")

    transport = make_transport(limits, network, ScriptedResolver(), client_factory=fail_client_creation, pool_factory=FailingPool)
    with invocation_failure_scope():
        with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal MCP unavailable$") as caught:
            await transport.list_tools(target)
        evidence = current_invocation_failure()
    assert caught.value.diagnostic.reason == "runtime_failure"
    assert isinstance(evidence, InvocationExceptionEvidence)
    assert evidence.exception_type == "RuntimeError"
    assert "in fail_client_creation" in evidence.stacktrace
    assert outcomes == ["client_creation_failed", "pool_close_failed"]
