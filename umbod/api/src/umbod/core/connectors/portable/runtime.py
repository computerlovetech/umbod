from asyncio import get_running_loop, timeout_at
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from hashlib import sha256
from math import isfinite

from pydantic import JsonValue
from umbod_sdk.connectors.api.http import HttpTransport
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from .check_result import checked_configuration_result
from .contracts import (
    PortableExecutionLimits,
    PortableHttpAccess,
    PortableToolFailure,
    PortableToolResult,
    PreparedPortableConnector,
)
from .ports import PortableExecutionError, PortableExecutionTimeout, PortableOutputError, PortableSandbox, PortableSession
from .targets import HTTP, HttpTargetInvocation, InvocationBindings, SandboxBindings, TargetCall, TargetRegistry
from .validation import (
    check_manifest_handlers,
    checked_result,
    enforce_schema,
    json_snapshot,
    read_manifest,
    snapshot_object,
    tool_for,
)


class PortableConnectorRuntime:
    def __init__(
        self, sandbox: PortableSandbox, transport: HttpTransport, limits: PortableExecutionLimits, targets: TargetRegistry,
    ) -> None:
        if not isfinite(limits.deadline_seconds) or limits.deadline_seconds <= 0 or limits.max_http_calls < 0:
            raise ValueError("Invalid portable execution limits")
        self._sandbox = sandbox
        self._transport = transport
        self._limits = limits
        self._targets = targets

    async def prepare(self, source: str) -> PreparedPortableConnector:
        async with self._deadline():
            async with self._sandbox.open(source, InvocationBindings().sandbox) as session:
                manifest = read_manifest(await session.manifest())
                check_manifest_handlers(manifest)
            return PreparedPortableConnector(source, _source_digest(source), json_snapshot(manifest))

    async def check_configuration(
        self, connector: PreparedPortableConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        async with self._deadline() as check_deadline:
            manifest = connector.manifest
            configuration = _checked_configuration(connector, configuration)
            async with self._verified_session(connector, InvocationBindings().sandbox, check_deadline) as session:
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
                connector, tool["handler_id"], {**arguments, "configuration": configuration}, check_deadline,
                InvocationBindings(TargetCall(HTTP, HttpTargetInvocation(manifest, access, transport, self._limits.max_http_calls))),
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
        check_deadline: Callable[[], None],
        bindings: InvocationBindings,
    ) -> object:
        async with self._verified_session(connector, bindings.sandbox, check_deadline) as session:
            try:
                async with bindings.activate(self._targets):
                    return await session.run(handler_id, arguments)
            except ExceptionGroup as errors:
                if len(errors.exceptions) == 1 and isinstance(errors.exceptions[0], PortableExecutionError):
                    raise errors.exceptions[0] from None
                raise

    @asynccontextmanager
    async def _verified_session(
        self, connector: PreparedPortableConnector, bindings: SandboxBindings, check_deadline: Callable[[], None],
    ) -> AsyncIterator[PortableSession]:
        if _source_digest(connector.source) != connector._source_digest:
            raise PortableExecutionError("Portable connector source changed after preparation")
        check_deadline()
        async with self._sandbox.open(connector.source, bindings) as session:
            if json_snapshot(read_manifest(await session.manifest())) != json_snapshot(connector.manifest):
                raise PortableExecutionError("Portable connector manifest changed after preparation")
            check_deadline()
            yield session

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
