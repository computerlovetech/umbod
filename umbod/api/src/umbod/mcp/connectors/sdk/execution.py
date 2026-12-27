from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from hmac import compare_digest, digest
from json import dumps
from typing import Protocol

from fastmcp.exceptions import ToolError, ValidationError
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import get_context
from fastmcp.tools import InputRequiredToolResult
from mcp.shared.exceptions import MCPError
from pydantic import JsonValue
from umbod_sdk.connectors.uploaded_file import UploadedFile

from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.sdk import SdkToolFailure, SdkToolResult
from umbod.core.connectors.sdk.contracts import PreparedSdkConnector
from umbod.core.connectors.sdk.draft_validation.models import ValidatedToolSnapshot
from umbod.core.connectors.sdk.managed.pinned_source import (
    PinnedSdkBundleReader, PinnedSdkSourceUnavailable,
)
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorNotFound
from umbod.core.connectors.sdk.managed.readiness import prepare_sdk_bundle
from umbod.core.connectors.sdk.managed.readiness_ports import ManagedSdkPreparationRuntime
from umbod.core.connectors.sdk.managed.runtime_projection import SdkCapabilityDescriptor, SdkIneligible
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.connectors.sdk.ports import SdkExecutionError, SdkOutputError
from umbod.core.connectors.sdk.targets import TargetBinding
from umbod.core.connectors.sdk.targets.read_policy import ReadPolicy, restrict_read_bindings
from umbod.core.connectors.sdk.validation import checked_result, validated_arguments
from umbod.core.invocation.failure_evidence import InvocationFailureOrigin, capture_invocation_exception
from umbod.core.invocation.policy import ConnectorInvocationDenied, ConnectorInvocationPolicyRecord
from umbod.core.invocation.tools.execution import PreparedToolExecution, ToolExecutionRequest, prepare_tool_execution
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.core.tool_exposure import ExposureMode
from umbod.mcp.connectors.file_app import upload_evidence
from umbod.mcp.connectors.approval import (
    ModernConnectorApprovalRequired, require_supported_connector_approval_protocol,
)
from umbod.mcp.responses.progress import operation_completed, operation_started
from umbod.mcp.signals.execution import McpToolExecutionPipelineFactory
from umbod.mcp.tools.errors import GuidedToolError, ToolResponseContractError

from .admission import Admission, AdmissionDenied, SdkAccess
from .read_routes import original_resource_uri


class SdkRuntime(ManagedSdkPreparationRuntime, Protocol):
    async def invoke_tool(
        self, connector: PreparedSdkConnector, operation: str, configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue], *bindings: TargetBinding,
    ) -> SdkToolResult: ...

    async def invoke_upload(
        self, connector: PreparedSdkConnector, operation: str, configuration: dict[str, JsonValue],
        file: UploadedFile, *bindings: TargetBinding,
    ) -> SdkToolResult: ...

    async def render_prompt(
        self, connector: PreparedSdkConnector, name: str, configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue], *bindings: TargetBinding,
    ) -> str: ...

    async def read_resource(
        self, connector: PreparedSdkConnector, uri: str, configuration: dict[str, JsonValue],
        *bindings: TargetBinding,
    ) -> JsonValue: ...


type SdkRuntimeFactory = Callable[
    [], AbstractAsyncContextManager[SdkRuntime]
]


class SdkRuntimePool:
    def __init__(self, factory: SdkRuntimeFactory) -> None:
        self._factory = factory
        self._runtime: SdkRuntime | SdkIneligible = (
            SdkIneligible.UNAVAILABLE
        )

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        async with self._factory() as runtime:
            self._runtime = runtime
            try:
                yield
            finally:
                self._runtime = SdkIneligible.UNAVAILABLE

    @property
    def runtime(self) -> SdkRuntime | SdkIneligible:
        return self._runtime


@dataclass(frozen=True, slots=True)
class _Upload:
    ticket: str = field(repr=False)
    file: UploadedFile = field(repr=False)

    def metadata(self) -> dict[str, JsonValue]:
        return {"file": upload_evidence(self.file)}


type ToolInput = dict[str, JsonValue] | _Upload


class SdkExecution:
    def __init__(
        self, access: SdkAccess, source: PinnedSdkBundleReader, pool: SdkRuntimePool,
        execution_pipelines: McpToolExecutionPipelineFactory, read_policy: ReadPolicy, ticket_key: bytes,
    ) -> None:
        self._access = access
        self._source = source
        self._pool = pool
        self._execution_pipelines = execution_pipelines
        self._read_policy = read_policy
        self._ticket_key = ticket_key

    def _runtime(self) -> SdkRuntime:
        runtime = self._pool.runtime
        if isinstance(runtime, SdkIneligible):
            raise AdmissionDenied()
        return runtime

    async def check_access(self, descriptor: SdkCapabilityDescriptor) -> None:
        self._runtime()
        route = "direct" if descriptor.capability.kind == "tool" else "read"
        await self._access.admit(self._access.token(), descriptor, route)

    async def read(self, descriptor: SdkCapabilityDescriptor, arguments: dict[str, JsonValue]) -> JsonValue:
        runtime = self._runtime()
        token = self._access.token()
        initial = await self._access.admit(token, descriptor, "read")
        values = _validate_arguments(descriptor, arguments)
        connector = await self._prepare(runtime, token, initial)
        current = partial(self._current, runtime, token, initial)
        bindings = restrict_read_bindings(tuple(
            target.binding(descriptor.connector_id, current) for target in initial.targets
        ), connector, self._read_policy)
        configuration: dict[str, JsonValue] = dict(initial.state.configuration.values)
        capability = descriptor.capability
        if capability.kind == "prompt":
            return await runtime.render_prompt(connector, capability.name, configuration, values, *bindings)
        uri = original_resource_uri(capability.key, values)
        return await runtime.read_resource(connector, uri, configuration, *bindings)

    async def upload_ticket(self, descriptor: SdkCapabilityDescriptor) -> str:
        self._runtime()
        token = self._access.token()
        admission = await self._access.admit(token, descriptor, "direct")
        return self._ticket(token, admission)

    def _ticket(self, token: AccessToken, admission: Admission) -> str:
        state = admission.state
        declaration = state.descriptor.capability.declaration
        if not isinstance(declaration, ValidatedToolSnapshot) or not declaration.upload:
            raise AdmissionDenied()
        if not isinstance(admission.policy, ConnectorInvocationPolicyRecord):
            raise AdmissionDenied()
        payload = dumps([
            "managed-upload", token.token, token.client_id, token.claims.get("sub"),
            str(state.descriptor.connector_id), declaration.model_dump(), state.pin.profile_id,
            state.pin.revision.source_sha256, state.configuration.values, admission.evidence,
            admission.policy.mode, admission.policy.revision,
        ], sort_keys=True, allow_nan=False).encode()
        return digest(self._ticket_key, payload, "sha256").hex()

    async def submit_upload(
        self, descriptor: SdkCapabilityDescriptor, ticket: str, file: UploadedFile,
    ) -> SdkToolResult | InputRequiredToolResult:
        return await self._invoke(descriptor, _Upload(ticket, file), "direct")

    async def invoke(
        self, descriptor: SdkCapabilityDescriptor, arguments: dict[str, JsonValue], route: ExposureMode,
    ) -> SdkToolResult | InputRequiredToolResult:
        return await self._invoke(descriptor, arguments, route)

    async def _invoke(
        self, descriptor: SdkCapabilityDescriptor, supplied: ToolInput, route: ExposureMode,
    ) -> SdkToolResult | InputRequiredToolResult:
        try:
            return await self._execute(descriptor, supplied, route)
        except ModernConnectorApprovalRequired as approval:
            return approval.result
        except AdmissionDenied:
            raise GuidedToolError(
                "SDK tool is not available",
                details=ToolErrorDetails(code="sdk_unavailable", message="SDK tool is not available. Check access and configuration.", issues=()),
                retry=RetryAdvice.NEVER,
            ) from None
        except ConnectorInvocationDenied:
            raise GuidedToolError(
                "Connector invocation denied",
                details=ToolErrorDetails(code="sdk_invocation_denied", message="Connector invocation denied. Check the approval policy.", issues=()),
                retry=RetryAdvice.NEVER,
            ) from None
        except _SdkArgumentsInvalid:
            raise ValidationError("Invalid SDK tool arguments") from None
        except SdkOutputError:
            operation_completed()
            raise ToolResponseContractError() from None
        except MCPError:
            raise
        except Exception:
            failure = ToolError("SDK tool execution failed")
        try:
            raise failure from None
        finally:
            failure.__context__ = None

    async def _execute(
        self, descriptor: SdkCapabilityDescriptor, supplied: ToolInput, route: ExposureMode,
    ) -> SdkToolResult:
        runtime = self._runtime()
        token = self._access.token()
        context = get_context()
        if isinstance(supplied, _Upload) or context.request_state is not None or context.input_responses is not None:
            initial = await self._access.admit(token, descriptor, route)
        else:
            initial = await self._access.begin_tool(token, descriptor, route)
        descriptor = initial.state.descriptor
        policy = initial.policy
        declaration = descriptor.capability.declaration
        if not isinstance(policy, ConnectorInvocationPolicyRecord) or not isinstance(declaration, ValidatedToolSnapshot):
            raise AdmissionDenied()
        if isinstance(supplied, _Upload):
            if not compare_digest(self._ticket(token, initial), supplied.ticket):
                raise AdmissionDenied()
            arguments = supplied.metadata()
        else:
            if declaration.upload:
                raise AdmissionDenied()
            arguments = supplied
        identity = CapabilityIdentity(
            connector_kind="sdk", connector_id=descriptor.permission_ref.connector_id,
            capability_kind="tool", capability_key=descriptor.capability.key,
        )
        request = ToolExecutionRequest(
            identity=identity, public_tool_name=sdk_public_tool_name(
                descriptor.connector_id, descriptor.declared_connector_id, descriptor.capability.key,
            ),
            arguments=arguments,
        )
        if policy.mode == "ask":
            require_supported_connector_approval_protocol(context)
        elif context.request_state is not None or context.input_responses is not None:
            raise ConnectorInvocationDenied("Connector invocation continuation requires Ask policy")
        pipeline = self._execution_pipelines.create(identity.connector_id, _sdk_result_is_error)

        async def prepare() -> PreparedToolExecution[SdkToolResult]:
            validated = _validate_arguments(descriptor, {} if isinstance(supplied, _Upload) else supplied)
            if self._access.token() is not token:
                raise AdmissionDenied()
            evidence = arguments if isinstance(supplied, _Upload) else validated
            payload = supplied if isinstance(supplied, _Upload) else validated
            return prepare_tool_execution(
                evidence, partial(self._dispatch, runtime, token, initial, payload),
                invocation_arguments={"arguments": evidence, **initial.evidence} if policy.mode == "ask" else evidence,
            )

        try:
            return await pipeline.execute(request, prepare)
        except ModernConnectorApprovalRequired as approval:
            if policy.mode != "ask" or approval.policy_revision != policy.revision:
                raise AdmissionDenied() from None
            raise

    async def _dispatch(
        self, runtime: SdkRuntime, token: AccessToken, initial: Admission, supplied: ToolInput,
    ) -> SdkToolResult:
        connector = await self._prepare(runtime, token, initial)
        configuration: dict[str, JsonValue] = dict(initial.state.configuration.values)
        descriptor = initial.state.descriptor
        try:
            current = partial(self._current, runtime, token, initial)
            bindings = tuple(target.binding(descriptor.connector_id, current) for target in initial.targets)
            operation_started()
            if isinstance(supplied, _Upload):
                result = await runtime.invoke_upload(
                    connector, descriptor.capability.key, configuration, supplied.file, *bindings,
                )
            else:
                result = await runtime.invoke_tool(
                    connector, descriptor.capability.key, configuration, supplied, *bindings,
                )
            if isinstance(result, SdkToolFailure):
                return result
            operation_completed()
            return checked_result(result)
        except SdkOutputError as error:
            capture_invocation_exception(error, InvocationFailureOrigin.CONNECTOR)
            raise
        except (
            SdkExecutionError,
            ModernConnectorApprovalRequired,
            ConnectorInvocationDenied,
            _SdkArgumentsInvalid,
        ) as error:
            capture_invocation_exception(error, InvocationFailureOrigin.CONNECTOR)
        raise _SdkRuntimeFailed() from None

    async def _current(self, runtime: SdkRuntime, token: AccessToken, admission: Admission) -> bool:
        try:
            current = await self._access.admit(token, admission.state.descriptor, admission.route)
        except AdmissionDenied:
            return False
        return current.matches(admission) and self._pool.runtime is runtime

    async def _prepare(
        self, runtime: SdkRuntime, token: AccessToken, admission: Admission,
    ) -> PreparedSdkConnector:
        state = admission.state
        try:
            bundle = await self._source.read_pinned_bundle(state.descriptor.connector_id)
            if bundle.pin != state.pin or not bundle.inventory.capabilities.matches(state.inventory.capabilities):
                raise AdmissionDenied()
            prepared = await prepare_sdk_bundle(runtime, bundle)
        except (ManagedConnectorNotFound, PinnedSdkSourceUnavailable, SdkExecutionError):
            raise AdmissionDenied() from None
        if not await self._current(runtime, token, admission):
            raise AdmissionDenied()
        return prepared


def _validate_arguments(
    descriptor: SdkCapabilityDescriptor, arguments: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    failure = "Invalid SDK tool arguments"
    try:
        return validated_arguments(descriptor.capability.input_schema, arguments, failure)
    except SdkExecutionError:
        raise _SdkArgumentsInvalid(failure) from None


def _sdk_result_is_error(result: object) -> bool:
    return isinstance(result, SdkToolFailure)


class _SdkArgumentsInvalid(ValidationError):
    pass


class _SdkRuntimeFailed(Exception):
    pass
