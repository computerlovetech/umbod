from umbod.mcp.connectors.downstream_mcp.personal_discovery import PersonalDiscoveryOperations
from functools import partial
from collections.abc import Awaitable, Callable

import anyio
import httpx2
from fastmcp.exceptions import ValidationError as ToolValidationError
from mcp.shared.exceptions import MCPError

from umbod.infrastructure import is_mcp_client_error

from umbod.core.invocation.failure_evidence import (
    InvocationFailureOrigin,
    capture_invocation_exception,
    capture_returned_failure,
    current_invocation_failure,
)

from umbod.core.invocation.diagnostics import InvocationFailureDiagnostic
from umbod.core.connectors.downstream_mcp.personal.tools import (
    InvokePersonalTool,
    PersonalRuntimeUnavailable,
    PersonalToolPolicyInvalid,
    PersonalToolRecord,
    PersonalToolRuntime,
    validate_contract_schema,
)
from umbod.core.connectors.downstream_mcp.personal.connections import PersonalAuthorizationHealthUnavailable
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.signals.diagnostics import invocation_failure
from typing import Any, Literal

from fastmcp.server.auth import AuthContext
from fastmcp.server.dependencies import get_context
from fastmcp.server.providers.proxy import ProxyTool
from fastmcp.tools import ToolResult
from fastmcp.tools.base import RawStructuredToolResult, Tool
from mcp.types import CallToolResult
from jsonschema.validators import validator_for
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from referencing import Registry

from umbod.core.capabilities import CapabilityIdentity
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.mcp.authorization import SharedDownstreamCapabilityComponent
from umbod.core.invocation import (
    ConnectorInvocationDenied,
)
from umbod.core.invocation.tools.execution import PreparedToolExecution, ToolExecutionRequest, ToolExecutionPipeline, prepare_tool_execution
from umbod.mcp.connectors.native import ModernConnectorApprovalRequired
from umbod.mcp.signals import McpToolIdentity
from umbod.mcp.tools.errors import ToolAuthorizationDenied
from umbod.mcp.connectors.native.tools.invocation.errors import ConnectorToolRecoveryResult


class _InitialDownstreamContext:
    def __init__(self, context: Any) -> None:
        self._context = context

    @property
    def request_state(self) -> None:
        return None

    @property
    def input_responses(self) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._context, name)


class AuthorizedDownstreamTool(Tool):
    @property
    def exposure_identity(self) -> tuple[str, str]:
        return self._identity.connector_id, self._identity.operation_name

    def __init__(
        self,
        *,
        identity: McpToolIdentity,
        options: dict[str, Any],
        public_name: str,
        execution_pipeline: ToolExecutionPipeline[ToolResult],
    ) -> None:
        super().__init__(name=public_name, **options)
        self._identity = identity
        self._execution_pipeline = execution_pipeline

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        request = self._execution_request(arguments)
        diagnostic_token = invocation_failure.set(None)
        try:
            return await self._execution_pipeline.execute(
                request,
                partial(self._prepare_execution, arguments),
            )
        except ModernConnectorApprovalRequired as approval:
            return approval.result
        except ConnectorInvocationDenied as error:
            raise ToolAuthorizationDenied("Connector invocation denied") from error
        finally:
            invocation_failure.reset(diagnostic_token)

    def _execution_request(self, arguments: dict[str, Any]) -> ToolExecutionRequest:
        return ToolExecutionRequest(
            identity=CapabilityIdentity(
                connector_kind="downstream_mcp",
                connector_id=self._identity.connector_id,
                capability_kind="tool",
            capability_key=self._identity.operation_name,
            ),
            public_tool_name=self._identity.tool_name,
            arguments=arguments,
        )

    async def _prepare_execution(
        self,
        arguments: dict[str, Any],
    ) -> PreparedToolExecution[ToolResult]:
        self._validate_arguments(arguments)
        return prepare_tool_execution(
            arguments,
            partial(self._invoke_downstream, arguments),
            arguments,
        )

    def _validate_arguments(self, arguments: dict[str, Any]) -> None:
        validator = validator_for(self.parameters)
        validator.check_schema(self.parameters)
        try:
            validator(self.parameters).validate(arguments)
        except ValidationError:
            raise ToolValidationError("Invalid tool arguments. Use arguments matching the tool input schema.") from None

    async def _invoke_downstream(self, arguments: dict[str, Any]) -> ToolResult:
        raise NotImplementedError


class AuthorizedDownstreamProxyTool(AuthorizedDownstreamTool, SharedDownstreamCapabilityComponent):
    def __init__(self, *, identity: McpToolIdentity, backend_tool: ProxyTool, ensure_access: Callable[[], Awaitable[None]], public_name: str, execution_pipeline: ToolExecutionPipeline[ToolResult]) -> None:
        options = _proxy_tool_options(backend_tool)
        super().__init__(identity=identity, options=options, public_name=public_name, execution_pipeline=execution_pipeline)
        self._backend_tool = backend_tool
        self._ensure_access = ensure_access

    def group_permission_ref(self, _context: AuthContext) -> ConnectorCapabilityRef:
        return ConnectorCapabilityRef(self._identity.connector_id, "tool", self._identity.operation_name)

    async def _invoke_downstream(self, arguments: dict[str, Any]) -> ToolResult:
        await self._ensure_access()
        context = _InitialDownstreamContext(get_context())
        try:
            result = await self._backend_tool.run(arguments, context=context)
        except Exception as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, _shared_failure_origin(error))
            invocation_failure.set(InvocationFailureDiagnostic(execution_mode="shared", stage="downstream", reason="downstream_exception"))
            return _safe_downstream_failure()
        if result.is_error:
            _capture_downstream_tool_error("shared")
            return _as_downstream_tool_error(result)
        return result


def _shared_failure_origin(error: BaseException) -> InvocationFailureOrigin:
    if isinstance(error, BaseExceptionGroup):
        return InvocationFailureOrigin.MCP if all(_shared_failure_origin(nested) == InvocationFailureOrigin.MCP for nested in error.exceptions) else InvocationFailureOrigin.INTERNAL
    if is_mcp_client_error(error) or isinstance(error, (MCPError, httpx2.HTTPError, TimeoutError, anyio.EndOfStream, anyio.BrokenResourceError, anyio.ClosedResourceError)):
        return InvocationFailureOrigin.MCP
    return InvocationFailureOrigin.INTERNAL


class _RawDownstreamToolError(RawStructuredToolResult, ConnectorToolRecoveryResult):
    pass


def _as_downstream_tool_error(result: ToolResult) -> ToolResult:
    result_type = _RawDownstreamToolError if isinstance(result, RawStructuredToolResult) else ConnectorToolRecoveryResult
    return result_type(
        content=result.content, structured_content=result.structured_content,
        meta=result.meta, is_error=True,
    )


def _capture_downstream_tool_error(execution_mode: Literal["shared", "personal"]) -> None:
    capture_returned_failure(InvocationFailureOrigin.MCP)
    invocation_failure.set(InvocationFailureDiagnostic(execution_mode=execution_mode, stage="downstream", reason="downstream_tool_error"))


def _safe_downstream_failure() -> ToolResult:
    return ToolResult(content="Tool invocation failed", is_error=True)


class AuthorizedPersonalTool(AuthorizedDownstreamTool):
    def __init__(self, *, identity: McpToolIdentity, record: PersonalToolRecord, runtime: PersonalToolRuntime, discovery: PersonalDiscoveryOperations, scope: str, public_name: str, execution_pipeline: ToolExecutionPipeline[ToolResult], options: dict[str, Any]) -> None:
        super().__init__(identity=identity, options=options, public_name=public_name, execution_pipeline=execution_pipeline)
        self._runtime = runtime
        self._discovery = discovery
        self._scope = scope
        self._command = InvokePersonalTool(identity=CapabilityIdentity(connector_kind="downstream_mcp", connector_id=record.definition.connector_id, capability_kind="tool", capability_key=record.tool.identity.downstream_name), inventory_revision=record.inventory_revision, fingerprint=record.fingerprint, arguments={})

    def _validate_arguments(self, arguments: dict[str, Any]) -> None:
        try:
            validate_contract_schema(self.parameters)
            Draft202012Validator(self.parameters, registry=Registry()).validate(arguments)
            return
        except ValidationError as error:
            capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            invocation_failure.set(InvocationFailureDiagnostic(execution_mode="personal", stage="arguments", reason="invalid_arguments"))
            raise ToolValidationError("Personal tool unavailable") from None
        except PersonalToolPolicyInvalid as error:
            capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            invocation_failure.set(InvocationFailureDiagnostic(execution_mode="personal", stage="arguments", reason="contract_mismatch"))
        except Exception as error:
            capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            invocation_failure.set(InvocationFailureDiagnostic(execution_mode="personal", stage="runtime", reason="runtime_failure"))
        raise RuntimeError("Personal tool unavailable")

    def same_discovery_identity(self, other: "AuthorizedPersonalTool") -> bool:
        return self._command == other._command

    def _in_request_scope(self) -> bool:
        scope = current_request_connector_scope()
        return not scope or scope == self._command.identity.connector_id

    async def is_authorized(self) -> bool:
        return self._in_request_scope() and await self._discovery.is_authorized(self._command, self._scope)

    async def _invoke_downstream(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            if not self._in_request_scope():
                raise PersonalRuntimeUnavailable("Personal tool unavailable")
            result = await self._runtime.execute(self._command.model_copy(update={"arguments": arguments}))
            downstream = CallToolResult(
                content=result.result["content"],
                isError=result.result.get("isError", False),
                structuredContent=result.result.get("structuredContent"),
                _meta=result.result.get("_meta"),
            )
            if downstream.is_error:
                if invocation_failure.get() is None:
                    _capture_downstream_tool_error("personal")
                if downstream.structured_content is not None and not isinstance(downstream.structured_content, dict):
                    return _RawDownstreamToolError.from_mcp_result(downstream)
                return ConnectorToolRecoveryResult.from_mcp_result(downstream)
            return ToolResult(
                content=downstream.content,
                structured_content=downstream.structured_content,
                meta=downstream.meta,
            )
        except PersonalAuthorizationHealthUnavailable as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            invocation_failure.set(InvocationFailureDiagnostic(execution_mode="personal", stage="authorization", reason="authorization_health_unavailable"))
        except PersonalRuntimeUnavailable as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            invocation_failure.set(error.diagnostic)
        except Exception as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            invocation_failure.set(InvocationFailureDiagnostic(execution_mode="personal", stage="runtime", reason="runtime_failure"))
        return _safe_downstream_failure()


def _proxy_tool_options(backend_tool: Tool) -> dict[str, Any]:
    field_names = (
        "version",
        "title",
        "description",
        "icons",
        "tags",
        "meta",
        "task_config",
        "parameters",
        "output_schema",
        "annotations",
        "execution",
        "auth",
        "timeout",
    )
    options = {name: getattr(backend_tool, name) for name in field_names}
    return options
