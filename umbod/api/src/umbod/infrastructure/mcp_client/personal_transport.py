import ssl
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import datetime
from typing import Protocol, TypedDict, Unpack

import anyio
import httpcore2
import httpx2
from mcp import types
from opentelemetry import context, trace
from mcp.shared.exceptions import MCPError
from pydantic import ValidationError

from umbod.core.invocation.failure_evidence import (
    InvocationFailureOrigin,
    capture_invocation_exception,
    current_invocation_failure,
)

from umbod.core.invocation.diagnostics import InvocationFailureDiagnostic, NoDownstreamResponse

from umbod.core.connectors.downstream_mcp.models import DiscoveredTool
from umbod.core.connectors.downstream_mcp.personal.tools import (
    PersonalAuthorizationRejected,
    PersonalRuntimeLimits,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
    PersonalToolCall,
    PersonalToolInventory,
    PersonalToolResult,
    contract_fingerprint,
    validate_contract_schema,
)
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalAuthorizationRejectedBeforeDispatch
from umbod.core.connectors.downstream_mcp.adapters.tool_mapping import bind_tool, map_sdk_tool
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime.http import PersonalHttpTransport, ResponseHeaderObserver
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime.network import PinnedPublicNetworkBackend, PublicAddressResolver
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime.redaction import contains_secret
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime.operation import OperationState
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime.wire_models import StrictCallToolResult

from umbod.core.network import McpAddressPolicy

from umbod.infrastructure.http.propagation import TracedMcpHttpClient
from umbod.tracing import trace_headers

from .client import is_mcp_client_error
from .ports import DownstreamMcpClient


PersonalMcpClientFactory = Callable[[str, Callable[..., httpx2.AsyncClient], float], DownstreamMcpClient]


class PersonalPoolOptions(TypedDict):
    ssl_context: ssl.SSLContext
    max_connections: int
    max_keepalive_connections: int
    retries: int
    http1: bool
    http2: bool
    network_backend: httpcore2.AsyncNetworkBackend


class PersonalPoolFactory(Protocol):
    def __call__(self, **options: Unpack[PersonalPoolOptions]) -> httpcore2.AsyncConnectionPool: ...


def _transport_failure_origin(error: BaseException) -> InvocationFailureOrigin:
    if isinstance(error, BaseExceptionGroup):
        return InvocationFailureOrigin.MCP if all(_transport_failure_origin(nested) == InvocationFailureOrigin.MCP for nested in error.exceptions) else InvocationFailureOrigin.INTERNAL
    if is_mcp_client_error(error) or isinstance(error, (MCPError, ValidationError, httpx2.HTTPError, TimeoutError, PersonalRuntimeUnavailable, anyio.EndOfStream, anyio.BrokenResourceError, anyio.ClosedResourceError)):
        return InvocationFailureOrigin.MCP
    return InvocationFailureOrigin.INTERNAL


def _capture_session_failure(error: Exception, wire: OperationState) -> InvocationFailureDiagnostic:
    origin = _transport_failure_origin(error)
    if current_invocation_failure() is None:
        capture_invocation_exception(error, origin)
    if wire.failed:
        return wire.diagnostic
    if isinstance(error, PersonalRuntimeUnavailable):
        return error.diagnostic
    return InvocationFailureDiagnostic(
        execution_mode="personal",
        stage="transport" if origin == InvocationFailureOrigin.MCP else "runtime",
        reason="timeout" if isinstance(error, (TimeoutError, httpx2.TimeoutException)) else "protocol_rejected" if origin == InvocationFailureOrigin.MCP else "runtime_failure",
        downstream_response=wire.response_evidence,
    )


class _PersonalHttpClient(TracedMcpHttpClient):
    def __init__(self, parent: trace.Span, **options: object) -> None:
        super().__init__(**options)
        self._parent = parent

    async def _send_single_request(self, request: httpx2.Request) -> httpx2.Response:
        with trace.use_span(self._parent, record_exception=False, set_status_on_exception=False):
            return await super()._send_single_request(request)


class _PersonalHttpTransport(PersonalHttpTransport):
    def _outgoing(self, request: httpx2.Request, body: bytes) -> httpcore2.Request:
        outgoing = super()._outgoing(request, body)
        parent = trace_headers().get("traceparent")
        if parent and request.headers.get("traceparent") == parent:
            outgoing.headers.append((b"traceparent", parent.encode("ascii")))
        return outgoing


class FastMCPPersonalMcpTransport:
    def __init__(
        self,
        limits: PersonalRuntimeLimits,
        clock: Callable[[], datetime],
        resolver: PublicAddressResolver,
        backend_factory: Callable[[], httpcore2.AsyncNetworkBackend],
        ssl_context: ssl.SSLContext,
        address_policy: McpAddressPolicy,
        *,
        client_factory: PersonalMcpClientFactory,
        pool_factory: PersonalPoolFactory,
    ) -> None:
        if not ssl_context.check_hostname or ssl_context.verify_mode != ssl.CERT_REQUIRED:
            raise ValueError("Personal MCP requires verified TLS")
        self._address_policy = address_policy
        self._ssl_context = ssl_context
        self._limits = limits
        self._clock = clock
        self._resolver = resolver
        self._backend_factory = backend_factory
        self._client_factory = client_factory
        self._pool_factory = pool_factory

    async def list_tools(self, target: PersonalRuntimeTarget) -> PersonalToolInventory:
        result = await self._operate(target, target)
        return PersonalToolInventory.model_validate(result)

    async def call_tool(self, command: PersonalToolCall) -> PersonalToolResult:
        result = await self._operate(command.target, command)
        return PersonalToolResult.model_validate(result)

    async def _operate(
        self, target: PersonalRuntimeTarget, operation: PersonalRuntimeTarget | PersonalToolCall
    ) -> dict[str, object]:
        budget = min(self._limits.operation_timeout_seconds, (target.expires_at - self._clock()).total_seconds() - 0.1)
        if budget <= 0:
            raise PersonalRuntimeUnavailable("Personal MCP unavailable", diagnostic=InvocationFailureDiagnostic(execution_mode="personal", stage="transport", reason="target_expired"))
        scope = anyio.CancelScope(deadline=anyio.current_time() + budget)
        wire = OperationState(target, self._limits, self._clock, scope, operation)
        async with AsyncExitStack() as pending_acquisition:
            return await self._operation_result(wire, budget, pending_acquisition)

    async def _operation_result(
        self, wire: OperationState, budget: float, pending_acquisition: AsyncExitStack
    ) -> dict[str, object]:
        target = wire.target
        try:
            with wire.scope:
                bridge = self._bridge(wire)
                pending_acquisition.push_async_callback(self._close_connections, (bridge.aclose,), wire, True)
                client = self._client(bridge, target, budget)
                pending_acquisition.pop_all()
                token = context.attach(context.Context())
                try:
                    result = await self._session(client, bridge, wire)
                finally:
                    context.detach(token)
                wire.check()
            if wire.failed or wire.scope.cancel_called:
                wire.check()
                raise PersonalRuntimeUnavailable("Personal MCP unavailable", diagnostic=wire.diagnostic)
            return result
        except (TimeoutError, httpx2.TimeoutException) as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, InvocationFailureOrigin.MCP)
            diagnostic = InvocationFailureDiagnostic(execution_mode="personal", stage="transport", reason="timeout")
        except PersonalRuntimeUnavailable as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, InvocationFailureOrigin.MCP)
            diagnostic = error.diagnostic
        except Exception as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, _transport_failure_origin(error))
            diagnostic = wire.diagnostic if wire.failed else InvocationFailureDiagnostic(execution_mode="personal", stage="transport" if _transport_failure_origin(error) == InvocationFailureOrigin.MCP else "runtime", reason="protocol_rejected" if _transport_failure_origin(error) == InvocationFailureOrigin.MCP else "runtime_failure", downstream_response=wire.response_evidence)
        if wire.authorization_rejected and wire.diagnostic.reason == "authorization_rejected":
            rejection = PersonalAuthorizationRejectedBeforeDispatch if wire.calls == 0 else PersonalAuthorizationRejected
            raise rejection("Personal MCP unavailable", diagnostic=wire.diagnostic) from None
        if wire.failed:
            diagnostic = wire.diagnostic
        elif anyio.current_time() >= wire.deadline:
            diagnostic = InvocationFailureDiagnostic(execution_mode="personal", stage="transport", reason="target_expired" if self._clock() >= target.expires_at else "timeout", downstream_response=wire.response_evidence)
        raise PersonalRuntimeUnavailable("Personal MCP unavailable", diagnostic=diagnostic) from None

    def _bridge(self, wire: OperationState) -> PersonalHttpTransport:
        pool = self._pool_factory(
            ssl_context=self._ssl_context, max_connections=2, max_keepalive_connections=0,
            retries=0, http1=True, http2=False,
            network_backend=PinnedPublicNetworkBackend(self._resolver, self._backend_factory(), wire.check, wire.target.access_token, lambda: ResponseHeaderObserver(wire), self._address_policy),
        )
        return _PersonalHttpTransport(pool, wire)

    def _client(self, bridge: PersonalHttpTransport, target: PersonalRuntimeTarget, budget: float) -> DownstreamMcpClient:
        parent = trace.get_current_span()

        def client_factory(**_sdk_options: object) -> httpx2.AsyncClient:
            return _PersonalHttpClient(
                parent,
                transport=bridge, trust_env=False, follow_redirects=False, auth=None,
                timeout=httpx2.Timeout(budget),
                headers={"Authorization": f"Bearer {target.access_token.get_secret_value()}"},
            )
        return self._client_factory(target.endpoint_url, client_factory, budget)

    async def _session(self, client: DownstreamMcpClient, bridge: PersonalHttpTransport, wire: OperationState) -> dict[str, object]:
        primary_failed = False
        primary_diagnostics: list[InvocationFailureDiagnostic] = []
        try:
            await client.__aenter__()
            inventory = await self._inventory(client, wire)
            if isinstance(wire.operation, PersonalToolCall):
                approved = PersonalToolInventory.model_validate(inventory)
                matches = tuple(tool for tool in approved.tools if tool.identity.downstream_name == wire.operation.tool_name)
                if len(matches) != 1 or contract_fingerprint(matches[0]) != wire.operation.expected_fingerprint:
                    wire.fail(InvocationFailureDiagnostic(execution_mode="personal", stage="transport", reason="contract_mismatch"))
                validate_contract_schema(matches[0].input_schema)
                if matches[0].output_schema_status == "present":
                    validate_contract_schema(matches[0].output_schema)
                wire.preflight_complete = True
                result = await self._call(client, wire.operation)
            else:
                result = inventory
            wire.check()
            if contains_secret(result, wire.target.access_token.get_secret_value()):
                wire.reject("protocol_rejected")
            return result
        except BaseException as error:
            primary_failed = True
            if isinstance(error, Exception):
                primary_diagnostics.append(_capture_session_failure(error, wire))
            raise
        finally:
            cleanup_errors = await self._close_connections((client.close, bridge.aclose), wire, primary_failed)
            if primary_diagnostics:
                wire.diagnostic = primary_diagnostics[0]
                wire.response_evidence = wire.diagnostic.downstream_response
                wire.failed = True
            if cleanup_errors:
                wire.diagnostic = InvocationFailureDiagnostic(
                    execution_mode="personal", stage="runtime",
                    reason="timeout" if isinstance(cleanup_errors[0], TimeoutError) else "runtime_failure",
                    downstream_response=NoDownstreamResponse(),
                )
                wire.response_evidence = wire.diagnostic.downstream_response
                wire.failed = True
                raise cleanup_errors[0]

    async def _close_connections(
        self, closers: tuple[Callable[[], Awaitable[None]], ...], wire: OperationState, primary_failed: bool
    ) -> list[Exception]:
        wire.cleaning_up = True
        cleanup_errors: list[Exception] = []
        for close in closers:
            try:
                with anyio.move_on_after(0.25, shield=True) as cleanup_scope:
                    await close()
                if cleanup_scope.cancel_called:
                    raise TimeoutError("Personal MCP cleanup unavailable")
            except Exception as error:
                if not primary_failed and not wire.failed and not cleanup_errors:
                    cleanup_errors.append(error)
                    if current_invocation_failure() is None:
                        capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
        return cleanup_errors

    async def _call(self, client: DownstreamMcpClient, operation: PersonalToolCall) -> dict[str, object]:
        raw = await client.call_tool_request(
            types.CallToolRequest(params=types.CallToolRequestParams(name=operation.tool_name, arguments=operation.arguments)),
            StrictCallToolResult,
        )
        return PersonalToolResult(result=raw.model_dump(mode="json", by_alias=True, exclude_none=True)).model_dump(mode="json")

    async def _inventory(self, client: DownstreamMcpClient, state: OperationState) -> dict[str, object]:
        tools: list[DiscoveredTool] = []
        names: set[str] = set()
        for page in range(self._limits.maximum_tool_pages):
            response = (
                await client.list_tools_page(types.PaginatedRequestParams(cursor=state.expected_cursor))
                if page else await client.list_tools_first_page()
            )
            for tool in response.tools:
                if len(tools) >= 256 or tool.name in names or len(tool.name) > 128:
                    state.reject("protocol_rejected")
                names.add(tool.name)
                tools.append(bind_tool(state.target.key.connector_id, map_sdk_tool(tool)))
            if response.next_cursor is None:
                return PersonalToolInventory(tools=tuple(tools)).model_dump(mode="json")
            if not response.next_cursor or response.next_cursor in state.cursors:
                state.reject("protocol_rejected")
            state.expected_cursor = response.next_cursor
        state.reject("protocol_rejected")
