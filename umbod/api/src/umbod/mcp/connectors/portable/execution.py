from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from enum import Enum, auto
from functools import partial
from typing import Protocol
from uuid import UUID

from fastmcp.exceptions import ToolError, ValidationError
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import get_context
from fastmcp.tools import InputRequiredToolResult
from mcp.shared.exceptions import MCPError
from pydantic import JsonValue
from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpTransport

from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.portable import PortableToolFailure, PortableToolResult
from umbod.core.connectors.portable.contracts import (
    PortableHttpAccess,
    PreparedPortableConnector,
)
from umbod.core.connectors.portable.managed.http_authentication import PortableHttpAuthenticationSnapshot
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.pinned_source import (
    DatabasePinnedPortableSourceReader,
    PinnedPortableSourceUnavailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.readiness import (
    OFFLINE_PORTABLE_HTTP_ACCESS,
    prepare_portable_bundle,
)
from umbod.core.connectors.portable.managed.readiness_ports import (
    ManagedPortablePreparationRuntime,
)
from umbod.core.connectors.portable.managed.runtime_projection import (
    PortableToolAdmission,
    PortableToolIneligible,
    read_portable_admission,
)
from umbod.core.connectors.portable.managed.tool_names import portable_public_tool_name
from umbod.core.connectors.portable.oauth import OAuthTokenProvider
from umbod.core.connectors.portable.ports import PortableExecutionError, PortableOutputError
from umbod.core.connectors.portable.validation import checked_result, enforce_schema, snapshot_object
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.failure_evidence import InvocationFailureOrigin, capture_invocation_exception
from umbod.core.invocation.policy import (
    ConnectorInvocationDenied,
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyRecord,
)
from umbod.core.invocation.policy_store import read_effective_connector_invocation_policy
from umbod.core.invocation.tools.execution import (
    PreparedToolExecution,
    ToolExecutionRequest,
    prepare_tool_execution,
)
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.persistence import Database
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.mcp.connectors.native.approval import (
    ModernConnectorApprovalRequired,
    require_supported_connector_approval_protocol,
)
from umbod.mcp.connectors.portable.http_execution import AdmittedPortableHttpsTransport
from umbod.mcp.auth.capability_permissions import PersistedCapabilityAuthority
from umbod.mcp.connectors.portable.request import PortableRequestCaller
from umbod.mcp.responses.progress import operation_completed, operation_started
from umbod.mcp.signals.execution import McpToolExecutionPipelineFactory
from umbod.mcp.tools.errors import GuidedToolError, ToolResponseContractError


class OfflinePortableToolRuntime(ManagedPortablePreparationRuntime, Protocol):
    async def invoke_tool(
        self,
        connector: PreparedPortableConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        access: PortableHttpAccess,
    ) -> PortableToolResult: ...

    async def invoke_tool_with_transport(
        self,
        connector: PreparedPortableConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        access: PortableHttpAccess,
        transport: HttpTransport,
    ) -> PortableToolResult: ...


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
    http: PortableHttpAuthenticationSnapshot

    def approval_arguments(self, arguments: dict[str, JsonValue]) -> dict[str, object]:
        if not self.http.targets or self.policy.mode != "ask":
            return dict(arguments)
        return {
            "arguments": arguments,
            "portable_revision": str(self.http.active_revision_id),
            "configuration_generation": str(self.tool.configuration.generation),
            "http_authentication_versions": {target: str(entry.version) for target, entry in self.http.configured.items()},
        }


class PortableToolExecution:
    def __init__(
        self,
        database: Database,
        authority: PersistedCapabilityAuthority,
        pool: PortableToolRuntimePool,
        caller: PortableRequestCaller,
        execution_pipelines: McpToolExecutionPipelineFactory,
        http_authentication: DatabasePortableHttpAuthenticationStore,
        oauth: OAuthTokenProvider,
    ) -> None:
        self._database = database
        self._http_authentication = http_authentication
        self._oauth = oauth
        self._authority = authority
        self._pool = pool
        self._caller = caller
        self._execution_pipelines = execution_pipelines

    async def invoke(
        self, operation: PortableOperation, arguments: dict[str, JsonValue]
    ) -> PortableToolResult | InputRequiredToolResult:
        try:
            return await self._execute(operation, arguments)
        except ModernConnectorApprovalRequired as approval:
            return approval.result
        except _PortableAdmissionDenied:
            raise GuidedToolError(
                "Portable tool is not available",
                details=ToolErrorDetails(code="portable_unavailable", message="Portable tool is not available. Check access and configuration.", issues=()),
                retry=RetryAdvice.NEVER,
            ) from None
        except ConnectorInvocationDenied:
            raise GuidedToolError(
                "Connector invocation denied",
                details=ToolErrorDetails(code="portable_invocation_denied", message="Connector invocation denied. Check the approval policy.", issues=()),
                retry=RetryAdvice.NEVER,
            ) from None
        except _PortableArgumentsInvalid:
            raise ValidationError("Invalid portable tool arguments") from None
        except PortableOutputError:
            operation_completed()
            raise ToolResponseContractError() from None
        except MCPError:
            raise
        except Exception:
            failure = ToolError("Portable tool execution failed")
        try:
            raise failure from None
        finally:
            failure.__context__ = None

    async def _execute(
        self, operation: PortableOperation, arguments: dict[str, JsonValue]
    ) -> PortableToolResult:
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
        if initial.policy.mode == "ask":
            require_supported_connector_approval_protocol(context)
        if initial.policy.mode == "direct" and (
            context.request_state is not None or context.input_responses is not None
        ):
            raise ConnectorInvocationDenied("Connector invocation continuation requires Ask policy")
        pipeline = self._execution_pipelines.create(identity.connector_id, _portable_result_is_error)

        async def prepare() -> PreparedToolExecution[PortableToolResult]:
            validated = _validate_portable_arguments(initial.tool, arguments)
            if self._caller.current_token() is not token:
                raise _PortableAdmissionDenied()
            return prepare_tool_execution(
                validated,
                partial(self._dispatch, runtime, token, operation, initial, validated),
                invocation_arguments=initial.approval_arguments(validated),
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
    ) -> PortableToolResult:
        connector = await self._prepare(runtime, operation, initial.tool)
        if connector is _PortableBundleAdmission.DENIED:
            raise _PortableAdmissionDenied()
        final = await self._admit(token, operation)
        if final != initial or self._pool.runtime is not runtime:
            raise _PortableAdmissionDenied()
        parameters = (connector, operation.operation_name, dict(final.tool.configuration.values), arguments)

        async def revalidate() -> None:
            try:
                current = await self._admit(token, operation)
            except _PortableAdmissionDenied:
                raise HttpPolicyDenied("Portable HTTP access denied") from None
            if current != initial or self._pool.runtime is not runtime:
                raise HttpPolicyDenied("Portable HTTP access denied")

        try:
            if final.http.targets:
                transport = AdmittedPortableHttpsTransport(
                    operation.connector_id, final.http, self._http_authentication, revalidate, self._oauth,
                )
                access = PortableHttpAccess(frozenset(final.http.configured))
                operation_started()
                result = await runtime.invoke_tool_with_transport(*parameters, access, transport)
            else:
                operation_started()
                result = await runtime.invoke_tool(*parameters, OFFLINE_PORTABLE_HTTP_ACCESS)
            if isinstance(result, PortableToolFailure):
                return result
            operation_completed()
            return checked_result(result)
        except PortableOutputError as error:
            capture_invocation_exception(error, InvocationFailureOrigin.CONNECTOR)
            raise
        except (
            PortableExecutionError,
            ModernConnectorApprovalRequired,
            ConnectorInvocationDenied,
            _PortableArgumentsInvalid,
        ) as error:
            capture_invocation_exception(error, InvocationFailureOrigin.CONNECTOR)
        raise _PortableRuntimeFailed() from None

    async def _admit(
        self, token: AccessToken, operation: PortableOperation
    ) -> _PortableInvocationAdmission:
        key = ConnectorInvocationPolicyKey(
            "portable", operation.permission_ref.connector_id, operation.operation_name
        )
        async with self._database.read_session() as session:
            if not await self._authority.allows(
                session, token, operation.permission_ref, allow_connector_grant=True
            ):
                raise _PortableAdmissionDenied()
            admission = await read_portable_admission(
                session, operation.connector_id, operation.operation_name
            )
            if isinstance(admission, PortableToolIneligible):
                raise _PortableAdmissionDenied()
            http_authentication = await self._http_authentication.read_in_session(session, operation.connector_id)
            if http_authentication.pin != admission.pin or not http_authentication.ready:
                raise _PortableAdmissionDenied()
            policy = await read_effective_connector_invocation_policy(session, key)
        if self._caller.current_token() is not token:
            raise _PortableAdmissionDenied()
        return _PortableInvocationAdmission(admission, policy, http_authentication)

    async def _prepare(
        self,
        runtime: OfflinePortableToolRuntime,
        operation: PortableOperation,
        admission: PortableToolAdmission,
    ) -> PreparedPortableConnector | _PortableBundleAdmission:
        try:
            bundle = await DatabasePinnedPortableSourceReader(self._database).read_pinned_bundle(operation.connector_id)
            if bundle.pin != admission.pin or admission.descriptor not in bundle.inventory.tools:
                return _PortableBundleAdmission.DENIED
            return await prepare_portable_bundle(runtime, bundle)
        except (ManagedConnectorNotFound, PinnedPortableSourceUnavailable):
            return _PortableBundleAdmission.DENIED
        except Exception:
            raise _PortableRuntimeFailed() from None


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
    return isinstance(result, PortableToolFailure)


class _PortableBundleAdmission(Enum):
    DENIED = auto()


class _PortableAdmissionDenied(ConnectorInvocationDenied):
    pass


class _PortableArgumentsInvalid(ValidationError):
    pass


class _PortableRuntimeFailed(Exception):
    pass
