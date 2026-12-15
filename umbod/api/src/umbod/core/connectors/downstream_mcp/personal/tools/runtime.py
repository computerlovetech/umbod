from collections.abc import Callable
from datetime import datetime

from jsonschema.exceptions import ValidationError

from umbod.core.invocation.failure_evidence import (
    InvocationFailureOrigin,
    capture_invocation_exception,
    current_invocation_failure,
)

from umbod.core.invocation.diagnostics import InvocationFailureDiagnostic, PERSONAL_RUNTIME_FAILURE

from ...models import DiscoveredTool
from ..connections import (
    MissingCanonicalPrincipal,
    PersonalAuthorizationHealthUnavailable,
    PersonalCaller,
    PersonalConnectionKey,
    RejectPersonalAuthorization,
    UnavailablePersonalCaller,
    require_personal_caller,
)
from .runtime_models import PersonalAuthorizationRejected, PersonalAuthorizationRequired, PersonalInventoryRefreshRequired
from .runtime_models import PersonalRuntimeAuthorizationQuery, PersonalRuntimeUnavailable, PersonalToolCall, PersonalToolResult
from .runtime_ports import PersonalMcpTransport, PersonalRuntimeCredentialSource
from .contract_validation import validate_arguments, validate_output
from .models import AdmitPersonalTool, InvokePersonalTool
from .ports import PersonalToolAccessStore
from .schema_validation import PersonalToolPolicyInvalid


_INVALID_OUTPUT = InvocationFailureDiagnostic(execution_mode="personal", stage="output", reason="invalid_output")


def _validate_result(tool: DiscoveredTool, result: PersonalToolResult) -> None:
    is_error = result.result.get("isError", False)
    if not isinstance(result.result.get("content"), list) or not isinstance(is_error, bool):
        raise PersonalRuntimeUnavailable("Personal tool unavailable", diagnostic=_INVALID_OUTPUT)
    if is_error:
        return
    if "structuredContent" in result.result:
        output = result.result["structuredContent"]
        if not isinstance(output, dict):
            raise PersonalRuntimeUnavailable("Personal tool unavailable", diagnostic=_INVALID_OUTPUT)
        validate_output(tool, output)
    elif tool.output_schema_status == "present":
        raise PersonalRuntimeUnavailable("Personal tool unavailable", diagnostic=_INVALID_OUTPUT)


class DisabledPersonalToolRuntime:
    async def execute(self, command: InvokePersonalTool) -> PersonalToolResult:
        del command
        raise PersonalRuntimeUnavailable("Personal tool unavailable")


class PersonalToolRuntimeService:
    def __init__(
        self,
        caller: PersonalCaller | UnavailablePersonalCaller,
        access: PersonalToolAccessStore,
        credentials: PersonalRuntimeCredentialSource,
        transport: PersonalMcpTransport,
        clock: Callable[[], datetime],
    ) -> None:
        self._caller = caller
        self._access = access
        self._credentials = credentials
        self._transport = transport
        self._clock = clock

    def _capture(self) -> PersonalCaller:
        try:
            return require_personal_caller(self._caller)
        except MissingCanonicalPrincipal as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            raise PersonalRuntimeUnavailable("Personal identity unavailable") from None

    async def execute(self, command: InvokePersonalTool) -> PersonalToolResult:
        stage = "context"
        try:
            context = self._capture()
            stage = "admission"
            admission = await self._access.admit(AdmitPersonalTool(
                query=PersonalRuntimeAuthorizationQuery(
                    key=PersonalConnectionKey(principal=context.principal, connector_id=command.identity.connector_id),
                    group_ids=context.groups.group_ids,
                    now=self._clock(),
                ),
                identity=command.identity,
                inventory_revision=command.inventory_revision,
                fingerprint=command.fingerprint,
            ))
            stage = "arguments"
            validate_arguments(admission.tool, command.arguments)
            stage = "admission"
            target = await self._credentials.acquire(admission, self._clock)
            stage = "transport"
            try:
                result = await self._transport.call_tool(PersonalToolCall(
                    target=target,
                    tool_name=command.identity.capability_key,
                    expected_fingerprint=command.fingerprint,
                    arguments=command.arguments,
                ))
            except PersonalAuthorizationRejected as error:
                if current_invocation_failure() is None:
                    capture_invocation_exception(error, InvocationFailureOrigin.MCP)
                await self._credentials.reject_authorization(RejectPersonalAuthorization(
                    key=target.key,
                    expected_connection_revision=target.authorization_revision,
                ))
                raise PersonalAuthorizationRequired("rejected", diagnostic=error.diagnostic.model_copy(update={"stage": "authorization", "reason": "authorization_rejected"})) from None
            stage = "output"
            _validate_result(admission.tool, result)
            return result
        except (PersonalAuthorizationRequired, PersonalInventoryRefreshRequired):
            raise
        except PersonalAuthorizationHealthUnavailable as error:
            capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            raise
        except PersonalRuntimeUnavailable as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, InvocationFailureOrigin.MCP if stage == "transport" else InvocationFailureOrigin.INTERNAL)
            diagnostic = error.diagnostic
            evidence = current_invocation_failure()
            if diagnostic == PERSONAL_RUNTIME_FAILURE and not (stage == "transport" and evidence is not None and evidence.origin == InvocationFailureOrigin.INTERNAL):
                diagnostic = {
                    "context": InvocationFailureDiagnostic(execution_mode="personal", stage="context", reason="context_unavailable"),
                    "admission": InvocationFailureDiagnostic(execution_mode="personal", stage="admission", reason="admission_denied"),
                    "transport": InvocationFailureDiagnostic(execution_mode="personal", stage="transport", reason="transport_failure"),
                }.get(stage, PERSONAL_RUNTIME_FAILURE)
        except (ValidationError, PersonalToolPolicyInvalid) as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            diagnostic = {
                "arguments": InvocationFailureDiagnostic(execution_mode="personal", stage="arguments", reason="invalid_arguments"),
                "output": _INVALID_OUTPUT,
            }.get(stage, PERSONAL_RUNTIME_FAILURE)
        except Exception as error:
            if current_invocation_failure() is None:
                capture_invocation_exception(error, InvocationFailureOrigin.INTERNAL)
            diagnostic = PERSONAL_RUNTIME_FAILURE
        raise PersonalRuntimeUnavailable("Personal tool unavailable", diagnostic=diagnostic)
