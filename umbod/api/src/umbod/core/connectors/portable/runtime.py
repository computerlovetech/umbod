from asyncio import get_running_loop, timeout_at
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from hashlib import sha256
from math import isfinite

from pydantic import JsonValue
from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, HttpRequestBoundary, HttpTransport, RawHttpResponse
from umbod_sdk.connectors.api.http_scope import HttpInvocation
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from .check_result import checked_configuration_result
from .contracts import (
    PortableExecutionLimits,
    PortableHttpAccess,
    PortableManifest,
    PortableToolFailure,
    PortableToolResult,
    PreparedPortableConnector,
)
from .ports import HttpDispatch, PortableExecutionError, PortableExecutionTimeout, PortableOutputError, PortableSandbox, PortableSession
from .validation import (
    check_manifest_handlers,
    checked_result,
    enforce_schema,
    json_snapshot,
    read_manifest,
    snapshot_object,
    tool_for,
)


class _TargetScopedTransport:
    def __init__(self, access: PortableHttpAccess, transport: HttpTransport) -> None:
        self._access = access
        self._transport = transport

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        if request.target not in self._access.approved_targets:
            raise HttpPolicyDenied("Portable HTTP target is not approved")
        return await self._transport.send(request)


class PortableConnectorRuntime:
    def __init__(self, sandbox: PortableSandbox, transport: HttpTransport, limits: PortableExecutionLimits) -> None:
        if not isfinite(limits.deadline_seconds) or limits.deadline_seconds <= 0 or limits.max_http_calls < 0:
            raise ValueError("Invalid portable execution limits")
        self._sandbox = sandbox
        self._transport = transport
        self._limits = limits

    async def prepare(self, source: str) -> PreparedPortableConnector:
        async with self._deadline():
            async with self._sandbox.open(source, _closed_dispatch) as session:
                manifest = read_manifest(await session.manifest())
                check_manifest_handlers(manifest)
            return PreparedPortableConnector(source, _source_digest(source), json_snapshot(manifest))

    async def check_configuration(
        self, connector: PreparedPortableConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        async with self._deadline() as check_deadline:
            manifest = connector.manifest
            configuration = _checked_configuration(connector, configuration)
            async with self._verified_session(connector, _closed_dispatch, check_deadline) as session:
                value = await session.run_configuration_check(
                    manifest["configuration_check_handler_id"], {"configuration": configuration},
                )
            return checked_configuration_result(value, manifest["configuration_schema"].get("properties", {}), configuration)

    async def invoke_tool(
        self,
        connector: PreparedPortableConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        access: PortableHttpAccess,
    ) -> PortableToolResult:
        return await self.invoke_tool_with_transport(
            connector, operation, configuration, arguments, access, self._transport,
        )

    async def invoke_tool_with_transport(
        self,
        connector: PreparedPortableConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        access: PortableHttpAccess,
        transport: HttpTransport,
    ) -> PortableToolResult:
        async with self._deadline() as check_deadline:
            manifest = connector.manifest
            tool = tool_for(manifest, operation)
            configuration = _checked_configuration(connector, configuration)
            arguments = snapshot_object(arguments, "Invalid portable tool arguments")
            if {"configuration", "context"}.intersection(arguments):
                raise PortableExecutionError("Invalid portable tool arguments")
            enforce_schema(tool["input_schema"], arguments, "Invalid portable tool arguments")
            result = await self._invoke(
                connector, tool["handler_id"], {**arguments, "configuration": configuration}, access,
                check_deadline, transport,
            )
            if isinstance(result, PortableToolFailure):
                return result
            try:
                value = checked_result(result)
                if "output_schema" in tool:
                    enforce_schema(tool["output_schema"], value, "Invalid portable tool output")
                return value
            except PortableExecutionError:
                failure = PortableOutputError("Invalid portable tool output")
            raise failure

    async def _invoke(
        self,
        connector: PreparedPortableConnector,
        handler_id: str,
        arguments: dict[str, JsonValue],
        access: PortableHttpAccess,
        check_deadline: Callable[[], None],
        transport: HttpTransport,
    ) -> object:
        manifest = connector.manifest
        active_dispatch: HttpDispatch = _closed_dispatch

        async def dispatch(request: object) -> dict[str, object]:
            return await active_dispatch(request)

        async with self._verified_session(connector, dispatch, check_deadline) as session:
            try:
                async with self._http_scope(manifest, access, transport) as invocation_dispatch:
                    active_dispatch = invocation_dispatch
                    try:
                        return await session.run(handler_id, arguments)
                    finally:
                        active_dispatch = _closed_dispatch
            except ExceptionGroup as errors:
                if len(errors.exceptions) == 1 and isinstance(errors.exceptions[0], PortableExecutionError):
                    raise errors.exceptions[0] from None
                raise

    @asynccontextmanager
    async def _verified_session(
        self, connector: PreparedPortableConnector, dispatch: HttpDispatch, check_deadline: Callable[[], None],
    ) -> AsyncIterator[PortableSession]:
        if _source_digest(connector.source) != connector._source_digest:
            raise PortableExecutionError("Portable connector source changed after preparation")
        check_deadline()
        async with self._sandbox.open(connector.source, dispatch) as session:
            if json_snapshot(read_manifest(await session.manifest())) != json_snapshot(connector.manifest):
                raise PortableExecutionError("Portable connector manifest changed after preparation")
            check_deadline()
            yield session

    @asynccontextmanager
    async def _http_scope(
        self, manifest: PortableManifest, access: PortableHttpAccess, transport: HttpTransport,
    ) -> AsyncIterator[HttpDispatch]:
        boundary = HttpRequestBoundary(
            targets=manifest["http_targets"],
            transport=_TargetScopedTransport(access, transport),
            **({"operations": manifest["http_operations"]} if "http_operations" in manifest else {}),
        )
        async with HttpInvocation(boundary) as invocation:
            remaining_calls = self._limits.max_http_calls

            async def dispatch(request: object) -> dict[str, object]:
                nonlocal remaining_calls
                if remaining_calls == 0:
                    return {"error": "limit_exceeded"}
                remaining_calls -= 1
                return await invocation.dispatch(request)

            yield dispatch

    @asynccontextmanager
    async def _deadline(self) -> AsyncIterator[Callable[[], None]]:
        clock = get_running_loop().time
        expires_at = clock() + self._limits.deadline_seconds
        deadline = timeout_at(expires_at)
        message = "Portable connector execution timed out"

        def check_deadline() -> None:
            if clock() >= expires_at:
                raise PortableExecutionTimeout(message)

        try:
            async with deadline:
                yield check_deadline
                check_deadline()
        except TimeoutError:
            if deadline.expired():
                raise PortableExecutionTimeout(message) from None
            raise PortableExecutionError(message) from None


def _source_digest(source: str) -> bytes:
    return sha256(source.encode("utf-8")).digest()


def _checked_configuration(
    connector: PreparedPortableConnector, configuration: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    configuration = snapshot_object(configuration, "Invalid portable configuration")
    enforce_schema(connector.manifest["configuration_schema"], configuration, "Invalid portable configuration")
    return configuration


async def _closed_dispatch(_request: object) -> dict[str, object]:
    return {"error": "invocation_closed"}
