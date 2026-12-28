from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Unpack

import anyio
import httpcore2
import httpx2
import pytest
from mcp import types

from tests.support.application_failures import CapturingApplicationFailures
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import (
    PersonalAuthorizationRejected,
    PersonalAuthorizationRejectedBeforeDispatch,
    PersonalToolCall,
    PersonalRuntimeLimits,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
)
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_ports import PersonalMcpTransport
from umbod.core.diagnostics import ApplicationFailure, CorrelatedFailureContext
from umbod.core.invocation.diagnostics import DownstreamHttpResponse
from umbod.core.invocation.failure_evidence import (
    InvocationExceptionEvidence,
    InvocationFailureOrigin,
    current_invocation_failure,
    invocation_failure_scope,
)
from umbod.infrastructure.mcp.client.client import create_personal_mcp_client
from umbod.infrastructure.mcp.client.personal_transport import PersonalPoolOptions
from umbod.infrastructure.mcp.client.ports import DownstreamMcpClient

from umbod.logging import create_application_failure_signal
from umbod.tracing import current_trace, operation_span

from .conftest import ScriptedNetwork, ScriptedResolver, make_transport
from .contracts import LOOKUP_FINGERPRINT


class CleanupRecorder:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, network: ScriptedNetwork) -> None:
        self.network = network
        self.listing_started = anyio.Event()
        self.outcomes: list[str] = []
        self._monkeypatch = monkeypatch
        self.failures = CapturingApplicationFailures()
        self.stalls: tuple[str, ...] = ()
        self.errors: tuple[str, ...] = ()
        self.close_error: type[Exception] = RuntimeError
        self.sdk_closed = anyio.Event()

    @property
    def anomalies(self) -> list[tuple[object, object]]:
        attributes = [dict(event.attributes) for event in self.failures.events]
        return [(item["cleanup.resource"], item["cleanup.reason"]) for item in attributes]

    async def record(self, resource: str) -> None:
        self.outcomes.append(resource)
        if resource in self.stalls:
            await anyio.sleep_forever()
        if resource in self.errors:
            raise self.close_error("Cleanup failure sentinel")

    def make_client(
        self, endpoint_url: str, http_client_factory: Callable[..., httpx2.AsyncClient], budget: float
    ) -> DownstreamMcpClient:
        client = create_personal_mcp_client(endpoint_url, http_client_factory, budget)
        close = client.close

        async def record_sdk_close() -> None:
            try:
                await close()
            finally:
                self.sdk_closed.set()
            await self.record("sdk_client")

        self._monkeypatch.setattr(client, "close", record_sdk_close)
        return client

    def stalled_listing(
        self, endpoint_url: str, http_client_factory: Callable[..., httpx2.AsyncClient], budget: float
    ) -> DownstreamMcpClient:
        client = self.make_client(endpoint_url, http_client_factory, budget)

        async def wait_for_cancellation() -> types.ListToolsResult:
            self.listing_started.set()
            await anyio.sleep_forever()
            raise AssertionError("Expected cancellation")

        self._monkeypatch.setattr(client, "list_tools_first_page", wait_for_cancellation)
        return client

    def make_pool(self, **options: Unpack[PersonalPoolOptions]) -> httpcore2.AsyncConnectionPool:
        pool = httpcore2.AsyncConnectionPool(**options)
        close = pool.aclose

        async def record_pool_close() -> None:
            await close()
            if self.sdk_closed.is_set():
                await self.record("http_bridge")

        self._monkeypatch.setattr(pool, "aclose", record_pool_close)
        return pool


@pytest.fixture
def cleanup(monkeypatch: pytest.MonkeyPatch, network: ScriptedNetwork) -> CleanupRecorder:
    return CleanupRecorder(monkeypatch, network)


@pytest.fixture
def transport(
    limits: PersonalRuntimeLimits, network: ScriptedNetwork, cleanup: CleanupRecorder,
) -> PersonalMcpTransport:
    return make_transport(
        limits, network, ScriptedResolver(), client_factory=cleanup.make_client, pool_factory=cleanup.make_pool,
        application_failures=cleanup.failures,
    )


@pytest.fixture
def command(target: PersonalRuntimeTarget) -> PersonalToolCall:
    return PersonalToolCall(target=target, tool_name="lookup", expected_fingerprint=LOOKUP_FINGERPRINT, arguments={})


@pytest.mark.asyncio
@pytest.mark.parametrize("stalls", [("sdk_client",), ("http_bridge",), ("sdk_client", "http_bridge")])
async def test_cleanup_timeout_returns_confirmed_tool_result_once(
    command: PersonalToolCall, transport: PersonalMcpTransport, cleanup: CleanupRecorder, stalls: tuple[str, ...],
) -> None:
    cleanup.stalls = stalls
    network = cleanup.network
    network.call_result["isError"] = stalls == ("http_bridge",)
    with anyio.fail_after(2), invocation_failure_scope():
        result = await transport.call_tool(command)
        assert current_invocation_failure() is None
    assert result.result == {**network.call_result, "resultType": "complete"}
    assert [body["method"] for _, _, body in network.requests] == [
        "initialize", "notifications/initialized", "tools/list", "tools/call",
    ]
    assert cleanup.outcomes == ["sdk_client", "http_bridge"]
    assert cleanup.anomalies == [(resource, "timeout") for resource in stalls]


@pytest.mark.asyncio
async def test_inventory_survives_target_and_operation_expiry_during_pool_cleanup(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork, cleanup: CleanupRecorder,
) -> None:
    def clock() -> datetime:
        return target.expires_at if cleanup.sdk_closed.is_set() else target.expires_at - timedelta(minutes=1)

    cleanup.stalls = ("http_bridge",)
    transport = make_transport(
        limits.model_copy(update={"operation_timeout_seconds": 0.2}), network, ScriptedResolver(), clock=clock,
        client_factory=cleanup.make_client, pool_factory=cleanup.make_pool, application_failures=cleanup.failures,
    )
    with anyio.fail_after(2), invocation_failure_scope():
        inventory = await transport.list_tools(target)
        assert current_invocation_failure() is None
    assert [tool.identity.downstream_name for tool in inventory.tools] == ["lookup"]
    assert cleanup.outcomes == ["sdk_client", "http_bridge"]
    assert cleanup.anomalies == [("http_bridge", "timeout")]


@pytest.mark.asyncio
@pytest.mark.parametrize("anomalies", [
    (("sdk_client",), ()),
    (("sdk_client",), ("http_bridge",)),
    (("http_bridge",), ("sdk_client",)),
])
async def test_ordinary_close_error_remains_fatal_even_with_another_timeout(
    command: PersonalToolCall, transport: PersonalMcpTransport, cleanup: CleanupRecorder,
    anomalies: tuple[tuple[str, ...], tuple[str, ...]],
) -> None:
    cleanup.network.session = True
    cleanup.errors, cleanup.stalls = anomalies
    operation = transport.call_tool(command) if cleanup.stalls else transport.list_tools(command.target)
    with anyio.fail_after(2), pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal MCP unavailable$") as caught:
        await operation
    assert caught.value.diagnostic.reason == "runtime_failure"
    assert cleanup.outcomes == ["sdk_client", "http_bridge"]
    assert cleanup.anomalies == [
        (resource, "timeout" if resource in cleanup.stalls else "close_error")
        for resource in cleanup.outcomes if resource in cleanup.errors or resource in cleanup.stalls
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("rejection", [
    ("initialize", 503, PersonalRuntimeUnavailable),
    ("tools/list", 401, PersonalAuthorizationRejectedBeforeDispatch),
    ("tools/call", 401, PersonalAuthorizationRejected),
])
async def test_cleanup_anomalies_preserve_primary_rejection(
    command: PersonalToolCall, transport: PersonalMcpTransport, cleanup: CleanupRecorder,
    rejection: tuple[str, int, type[PersonalRuntimeUnavailable]],
) -> None:
    method, status, expected = rejection
    network = cleanup.network
    network.rpc_status[method] = status
    network.response_headers["www-authenticate"] = 'Bearer error="invalid_token"'
    cleanup.errors = ("sdk_client",)
    cleanup.stalls = ("http_bridge",)
    with anyio.fail_after(2), invocation_failure_scope():
        with pytest.raises(PersonalRuntimeUnavailable) as caught:
            await transport.call_tool(command)
        evidence = current_invocation_failure()
    assert type(caught.value) is expected
    assert caught.value.diagnostic.reason == ("http_rejected" if status == 503 else "authorization_rejected")
    assert caught.value.diagnostic.downstream_response == DownstreamHttpResponse(status_code=status)
    assert isinstance(evidence, InvocationExceptionEvidence)
    assert evidence.origin == InvocationFailureOrigin.MCP
    assert sum(body.get("method") == "tools/call" for _, _, body in network.requests) == int(method == "tools/call")
    assert cleanup.anomalies == [("sdk_client", "close_error"), ("http_bridge", "timeout")]


@pytest.mark.asyncio
async def test_operation_deadline_still_fails_before_cleanup(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork, cleanup: CleanupRecorder,
) -> None:
    cleanup.stalls = ("http_bridge",)
    transport = make_transport(
        limits.model_copy(update={"operation_timeout_seconds": 0.1}), network, ScriptedResolver(),
        client_factory=cleanup.stalled_listing, pool_factory=cleanup.make_pool, application_failures=cleanup.failures,
    )
    with anyio.fail_after(2), pytest.raises(PersonalRuntimeUnavailable) as caught:
        await transport.list_tools(target)
    assert caught.value.diagnostic.reason == "timeout"
    assert caught.value.diagnostic.stage == "transport"
    assert cleanup.anomalies == [("http_bridge", "timeout")]


@pytest.mark.asyncio
async def test_independent_timeout_exception_is_not_a_cleanup_budget_expiry(
    target: PersonalRuntimeTarget, transport: PersonalMcpTransport, cleanup: CleanupRecorder,
) -> None:
    cleanup.errors = ("sdk_client",)
    cleanup.close_error = TimeoutError
    with invocation_failure_scope():
        with pytest.raises(PersonalRuntimeUnavailable) as caught:
            await transport.list_tools(target)
        evidence = current_invocation_failure()
    assert caught.value.diagnostic.stage == "runtime"
    assert caught.value.diagnostic.reason == "timeout"
    assert isinstance(evidence, InvocationExceptionEvidence)
    assert evidence.origin == InvocationFailureOrigin.INTERNAL
    assert evidence.exception_type == "TimeoutError"
    assert cleanup.outcomes == ["sdk_client", "http_bridge"]
    assert cleanup.anomalies == [("sdk_client", "close_error")]


@pytest.mark.asyncio
async def test_concurrent_calls_report_only_stalled_cleanup_despite_observer_failure(
    command: PersonalToolCall, limits: PersonalRuntimeLimits, cleanup: CleanupRecorder,
) -> None:
    signal = create_application_failure_signal()
    attempted: list[ApplicationFailure] = []

    def fail(event: ApplicationFailure) -> None:
        attempted.append(event)
        raise RuntimeError("observer-secret")

    signal.connect("broken", fail)
    signal.connect("capture", cleanup.failures.send)
    transport = make_transport(
        limits, cleanup.network, ScriptedResolver(), client_factory=cleanup.make_client, application_failures=signal,
    )
    correlations: dict[str, CorrelatedFailureContext] = {}

    async def invoke(name: str) -> None:
        with operation_span(name), invocation_failure_scope():
            active = current_trace()
            assert active is not None
            correlations[name] = CorrelatedFailureContext(active.trace_id, active.span_id)
            result = await transport.call_tool(command)
            assert result.result == {**cleanup.network.call_result, "resultType": "complete", "isError": False}
            assert current_trace() == active
            assert current_invocation_failure() is None

    cleanup.stalls = ("sdk_client",)
    with anyio.fail_after(2):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(invoke, "stalled")
            await cleanup.sdk_closed.wait()
            cleanup.stalls = ()
            await invoke("clean")
    assert correlations["stalled"] != correlations["clean"]
    event, = cleanup.failures.events
    assert attempted == [event]
    assert event.correlation == correlations["stalled"]
    assert cleanup.anomalies == [("sdk_client", "timeout")]
    assert "secret" not in event.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 503])
async def test_cancellation_during_shielded_close_propagates_after_both_closers(
    target: PersonalRuntimeTarget, transport: PersonalMcpTransport, cleanup: CleanupRecorder, status: int,
) -> None:
    cleanup.network.status = status
    caller_scope = anyio.CancelScope()
    cleanup.stalls = ("sdk_client",)

    async def cancel_during_close() -> None:
        await cleanup.sdk_closed.wait()
        caller_scope.cancel()

    with anyio.fail_after(2):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(cancel_during_close)
            with caller_scope:
                await transport.list_tools(target)
    assert caller_scope.cancelled_caught
    assert cleanup.outcomes == ["sdk_client", "http_bridge"]
    assert cleanup.anomalies == [("sdk_client", "timeout")]


@pytest.mark.asyncio
async def test_sdk_cleanup_failure_preserves_caller_cancellation(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
    cleanup: CleanupRecorder,
) -> None:
    caller_scope = anyio.CancelScope()
    cleanup.errors = ("sdk_client",)

    async def cancel_after_listing_starts() -> None:
        await cleanup.listing_started.wait()
        caller_scope.cancel()

    transport = make_transport(
        limits, network, ScriptedResolver(), client_factory=cleanup.stalled_listing,
        pool_factory=cleanup.make_pool, application_failures=cleanup.failures,
    )
    with anyio.fail_after(2):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(cancel_after_listing_starts)
            with caller_scope:
                await transport.list_tools(target)
    assert caller_scope.cancelled_caught
    assert cleanup.outcomes == ["sdk_client", "http_bridge"]


@pytest.mark.asyncio
async def test_failed_client_creation_closes_pool_without_masking_the_failure(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
) -> None:
    failures = CapturingApplicationFailures()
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

    transport = make_transport(limits, network, ScriptedResolver(), client_factory=fail_client_creation, pool_factory=FailingPool, application_failures=failures)
    with invocation_failure_scope():
        with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal MCP unavailable$") as caught:
            await transport.list_tools(target)
        evidence = current_invocation_failure()
    assert caught.value.diagnostic.reason == "runtime_failure"
    assert isinstance(evidence, InvocationExceptionEvidence)
    assert evidence.exception_type == "RuntimeError"
    assert "in fail_client_creation" in evidence.stacktrace
    assert outcomes == ["client_creation_failed", "pool_close_failed"]
    assert len(failures.events) == 1
    attributes = dict(failures.events[0].attributes)
    assert attributes["cleanup.resource"] == "http_bridge"
    assert attributes["cleanup.reason"] == "close_error"
