from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from fastmcp.exceptions import ToolError, ValidationError
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import get_context
from fastmcp.tools import InputRequiredToolResult
from pydantic import JsonValue

from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.portable.contracts import (
    PortableHttpAccess,
    PreparedPortableConnector,
)
from umbod.core.connectors.portable.managed.catalog_store import (
    DatabaseManagedConnectorCatalogStore,
)
from umbod.core.connectors.portable.managed.pinned_source import (
    DatabasePinnedPortableSourceReader,
)
from umbod.core.connectors.portable.managed.readiness import (
    OFFLINE_PORTABLE_HTTP_ACCESS,
    ManagedPortableReadiness,
)
from umbod.core.connectors.portable.managed.readiness_ports import (
    ManagedPortablePreparationRuntime,
)
from umbod.core.connectors.portable.managed.readiness_store import (
    DatabaseManagedPortableReadinessStore,
)
from umbod.core.connectors.portable.managed.runtime_projection import (
    PortableToolAdmission,
    PortableToolIneligible,
    read_portable_admission,
)
from umbod.core.connectors.portable.managed.tool_names import portable_public_tool_name
from umbod.core.connectors.portable.ports import PortableExecutionError
from umbod.core.connectors.portable.validation import checked_result, enforce_schema, snapshot_object
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.policy import (
    ConnectorInvocationDenied,
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyRecord,
)
from umbod.core.invocation.policy_store import read_connector_invocation_policy
from umbod.core.invocation.tools.execution import (
    PreparedToolExecution,
    ToolExecutionRequest,
    prepare_tool_execution,
)
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.persistence import Database
from umbod.mcp.connectors.native.approval import ModernConnectorApprovalRequired
from umbod.mcp.connectors.portable.permissions import PersistedPortableToolAuthority
from umbod.mcp.connectors.portable.request import PortableRequestCaller
from umbod.mcp.signals.execution import McpToolExecutionPipelineFactory


class OfflinePortableToolRuntime(ManagedPortablePreparationRuntime, Protocol):
    async def invoke_tool(
        self,
        connector: PreparedPortableConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        access: PortableHttpAccess,
    ) -> JsonValue: ...


type OfflinePortableToolRuntimeFactory = Callable[
    [], AbstractAsyncContextManager[OfflinePortableToolRuntime]
]


class PortableToolRuntimePool:
    def __init__(self, factory: OfflinePortableToolRuntimeFactory) -> None:
        self._factory = factory
        self._runtime: OfflinePortableToolRuntime | PortableToolIneligible = (
            PortableToolIneligible.UNAVAILABLE
        )

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        async with self._factory() as runtime:
            self._runtime = runtime
            try:
                yield
            finally:
                self._runtime = PortableToolIneligible.UNAVAILABLE

    @property
    def runtime(self) -> OfflinePortableToolRuntime | PortableToolIneligible:
        return self._runtime


@dataclass(frozen=True, slots=True)
class PortableOperation:
    connector_id: UUID
    operation_name: str

    @property
    def permission_ref(self) -> ConnectorCapabilityRef:
        return ConnectorCapabilityRef(
            portable_permission_id(self.connector_id), "tool", self.operation_name
        )


@dataclass(frozen=True, slots=True)
class _PortableInvocationAdmission:
    tool: PortableToolAdmission
    policy: ConnectorInvocationPolicyRecord


class PortableToolExecution:
    def __init__(
        self,
        database: Database,
        authority: PersistedPortableToolAuthority,
        pool: PortableToolRuntimePool,
        caller: PortableRequestCaller,
        execution_pipelines: McpToolExecutionPipelineFactory,
        *,
        code_mode: bool,
    ) -> None:
        self._database = database
        self._authority = authority
        self._pool = pool
        self._caller = caller
        self._execution_pipelines = execution_pipelines
        self._code_mode = code_mode

    async def invoke(
        self, operation: PortableOperation, arguments: dict[str, JsonValue]
    ) -> JsonValue | InputRequiredToolResult:
        try:
            return await self._execute(operation, arguments)
        except ModernConnectorApprovalRequired as approval:
            return approval.result
        except _PortableAdmissionDenied:
            raise ToolError("Portable tool is not available") from None
        except ConnectorInvocationDenied:
            raise ToolError("Connector invocation denied") from None
        except _PortableArgumentsInvalid:
            raise ValidationError("Invalid portable tool arguments") from None
        except Exception:
            raise ToolError("Portable tool execution failed") from None

    async def _execute(
        self, operation: PortableOperation, arguments: dict[str, JsonValue]
    ) -> JsonValue:
        runtime = self._pool.runtime
        token = self._caller.current_token()
        if token is None or isinstance(runtime, PortableToolIneligible):
            raise _PortableAdmissionDenied()
        identity = CapabilityIdentity(
            connector_kind="portable",
            connector_id=operation.permission_ref.connector_id,
            capability_kind="tool",
            capability_key=operation.operation_name,
        )
        request = ToolExecutionRequest(
            identity=identity,
            public_tool_name=portable_public_tool_name(operation.connector_id, operation.operation_name),
            arguments=arguments,
        )
        initial = await self._admit(token, operation)
        context = get_context()
        if initial.policy.mode == "ask" and self._code_mode and context._is_modern_protocol():
            raise ConnectorInvocationDenied("Modern codemode approval is unsupported")
        if initial.policy.mode == "direct" and (
            context.request_state is not None or context.input_responses is not None
        ):
            raise ConnectorInvocationDenied("Connector invocation continuation requires Ask policy")
        pipeline = self._execution_pipelines.create(identity.connector_id, _portable_result_is_error)

        async def prepare() -> PreparedToolExecution[JsonValue]:
            validated = _validate_portable_arguments(initial.tool, arguments)
            if self._caller.current_token() is not token:
                raise _PortableAdmissionDenied()
            return prepare_tool_execution(
                validated,
                partial(self._dispatch, runtime, token, operation, initial, validated),
                invocation_arguments=validated,
            )

        try:
            return await pipeline.execute(request, prepare)
        except ModernConnectorApprovalRequired as approval:
            if initial.policy.mode != "ask" or approval.policy_revision != initial.policy.revision:
                raise _PortableAdmissionDenied() from None
            raise

    async def _dispatch(
        self,
        runtime: OfflinePortableToolRuntime,
        token: AccessToken,
        operation: PortableOperation,
        initial: _PortableInvocationAdmission,
        arguments: dict[str, JsonValue],
    ) -> JsonValue:
        connector = await self._prepare(runtime, operation, initial.tool)
        final = await self._admit(token, operation)
        if final != initial or self._pool.runtime is not runtime:
            raise _PortableAdmissionDenied()
        try:
            result = await runtime.invoke_tool(
                connector,
                operation.operation_name,
                dict(final.tool.configuration.values),
                arguments,
                OFFLINE_PORTABLE_HTTP_ACCESS,
            )
            return checked_result(result)
        except Exception:
            raise _PortableRuntimeFailed() from None

    async def _admit(
        self, token: AccessToken, operation: PortableOperation
    ) -> _PortableInvocationAdmission:
        key = ConnectorInvocationPolicyKey(
            "portable", operation.permission_ref.connector_id, operation.operation_name
        )
        async with self._database.read_session() as session:
            if not await self._authority.allows(session, token, operation.permission_ref):
                raise _PortableAdmissionDenied()
            admission = await read_portable_admission(
                session, operation.connector_id, operation.operation_name
            )
            if isinstance(admission, PortableToolIneligible):
                raise _PortableAdmissionDenied()
            policy = await read_connector_invocation_policy(session, key)
        if self._caller.current_token() is not token:
            raise _PortableAdmissionDenied()
        return _PortableInvocationAdmission(
            admission,
            policy if policy is not None else ConnectorInvocationPolicyRecord(key, "direct", 0),
        )

    async def _prepare(
        self,
        runtime: OfflinePortableToolRuntime,
        operation: PortableOperation,
        admission: PortableToolAdmission,
    ) -> PreparedPortableConnector:
        readiness = ManagedPortableReadiness(
            DatabaseManagedConnectorCatalogStore(self._database),
            DatabasePinnedPortableSourceReader(self._database),
            runtime,
            DatabaseManagedPortableReadinessStore(self._database),
        )
        try:
            connector = await readiness.prepare_pinned(operation.connector_id)
        except Exception:
            raise _PortableRuntimeFailed() from None
        if (
            not isinstance(connector, PreparedPortableConnector)
            or sha256(connector.source.encode("utf-8")).hexdigest()
            != admission.source_sha256
        ):
            raise _PortableAdmissionDenied()
        return connector


def _validate_portable_arguments(
    admission: PortableToolAdmission, arguments: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    failure = "Invalid portable tool arguments"
    try:
        validated = snapshot_object(arguments, failure)
        enforce_schema(admission.descriptor.input_schema, validated, failure)
    except PortableExecutionError:
        raise _PortableArgumentsInvalid(failure) from None
    return validated


def _portable_result_is_error(result: object) -> bool:
    return False


class _PortableAdmissionDenied(ConnectorInvocationDenied):
    pass


class _PortableArgumentsInvalid(ValidationError):
    pass


class _PortableRuntimeFailed(Exception):
    pass
