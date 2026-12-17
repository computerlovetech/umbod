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
    PersonalCallerProvider,
    PersonalConnectionKey,
    UnavailablePersonalCaller,
    require_personal_caller,
)
from .runtime_models import (
    PersonalAuthorizationRejected, PersonalAuthorizationRejectedBeforeDispatch, PersonalAuthorizationRequired,
    PersonalInventoryRefreshRequired, PersonalRenewalTemporary, RenewalNeeded, RenewedInventoryPending,
)
from .renewal import OperationRenewal
from .service import PersonalToolDiscoveryService
from .runtime_models import PersonalRuntimeAuthorizationQuery, PersonalRuntimeUnavailable, PersonalToolCall, PersonalToolResult
from .runtime_ports import PersonalMcpTransport, PersonalRenewal, PersonalRuntimeCredentialSource
from .contract_validation import validate_arguments, validate_output
from .models import AdmitPersonalTool, InvokePersonalTool, PersonalToolAdmission, PresentInventoryRevision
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
        *,
        renewal: PersonalRenewal,
        callers: PersonalCallerProvider,
    ) -> None:
        self._renewal = renewal
        self._callers = callers
        self._discovery = PersonalToolDiscoveryService(credentials, access, transport, clock, renewal=renewal)
        self._caller = caller
        self._access = access
        self._credentials = credentials
        self._transport = transport
        self._clock = clock

    async def _current(self, request: AdmitPersonalTool) -> AdmitPersonalTool:
        caller = await self._callers.get_caller()
        if not isinstance(caller, PersonalCaller) or caller.principal != request.query.key.principal:
            raise PersonalRuntimeUnavailable("Personal caller changed")
        groups = tuple(group for group in request.query.group_ids if group in caller.groups.group_ids)
        query = request.query.model_copy(update={"group_ids": groups, "now": self._clock()})
        return request.model_copy(update={"query": query})

    async def _resume(
        self, request: AdmitPersonalTool, revision: str, renewal: OperationRenewal,
    ) -> PersonalToolAdmission:
        current = await self._current(request)
        try:
            return await self._access.readmit(current, revision)
        except PersonalInventoryRefreshRequired:
            pass
        try:
            await self._discovery.reload(
                current.query, revision, renewal,
                previous_inventory=PresentInventoryRevision(kind="present", revision=request.inventory_revision),
            )
        except PersonalInventoryRefreshRequired:
            pass
        return await self._access.readmit(await self._current(request), revision)

    async def _admit(self, request: AdmitPersonalTool, renewal: OperationRenewal) -> PersonalToolAdmission:
        try:
            admission = await self._access.admit(request)
        except RenewedInventoryPending as pending:
            renewal.consume_attempt()
            return await self._resume(request, pending.revision, renewal)
        except RenewalNeeded as error:
            revision = await renewal.required(error)
            return await self._resume(request, revision, renewal)
        return admission

    async def _recover_rejection(
        self, error: PersonalAuthorizationRejected, admission: PersonalToolAdmission, renewal: OperationRenewal,
    ) -> PersonalToolAdmission | PersonalToolResult:
        if current_invocation_failure() is None:
            capture_invocation_exception(error, InvocationFailureOrigin.MCP)
        safe = isinstance(error, PersonalAuthorizationRejectedBeforeDispatch)
        try:
            revision = await renewal.rejected(admission.binding)
            resumed = await self._resume(admission.command, revision, renewal)
        except PersonalAuthorizationRequired as failure:
            diagnostic = error.diagnostic.model_copy(update={"stage": "authorization", "reason": "authorization_rejected"})
            if safe:
                raise PersonalAuthorizationRequired(failure.reason, diagnostic=diagnostic) from None
            if failure.reason == "client_unsupported":
                raise PersonalAuthorizationRequired("client_unsupported_after_dispatch", diagnostic=diagnostic) from None
            raise PersonalAuthorizationRequired("rejected", diagnostic=diagnostic) from None
        except PersonalRuntimeUnavailable:
            if safe:
                raise
        else:
            if safe:
                return resumed
        return PersonalToolResult(result={"isError": True, "content": [{
            "type": "text",
            "text": "The operation outcome is unknown. Verify it before retrying. Do not automatically replay this operation.",
        }]})

    async def _dispatch(
        self, command: InvokePersonalTool, admission: PersonalToolAdmission, renewal: OperationRenewal,
    ) -> PersonalToolResult:
        while True:
            try:
                target = await self._credentials.acquire(admission, self._clock)
            except RenewedInventoryPending as pending:
                renewal.consume_attempt()
                admission = await self._resume(admission.command, pending.revision, renewal)
                continue
            except RenewalNeeded as error:
                revision = await renewal.required(error)
                admission = await self._resume(admission.command, revision, renewal)
                continue
            try:
                return await self._transport.call_tool(PersonalToolCall(
                    target=target,
                    tool_name=command.identity.capability_key,
                    expected_fingerprint=command.fingerprint,
                    arguments=command.arguments,
                ))
            except PersonalAuthorizationRejected as error:
                recovery = await self._recover_rejection(error, admission, renewal)
                if isinstance(recovery, PersonalToolResult):
                    return recovery
                admission = recovery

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
            request = AdmitPersonalTool(
                query=PersonalRuntimeAuthorizationQuery(
                    key=PersonalConnectionKey(principal=context.principal, connector_id=command.identity.connector_id),
                    group_ids=context.groups.group_ids,
                    now=self._clock(),
                ),
                identity=command.identity,
                inventory_revision=command.inventory_revision,
                fingerprint=command.fingerprint,
            )
            renewal = OperationRenewal(self._renewal, self._credentials)
            admission = await self._admit(request, renewal)
            stage = "arguments"
            validate_arguments(admission.tool, command.arguments)
            stage = "admission"
            if not renewal.attempted and admission.binding.renewal_due(self._clock()):
                revision = await renewal.proactive(admission.binding)
                admission = await self._resume(request, revision, renewal)
            stage = "transport"
            result = await self._dispatch(command, admission, renewal)
            stage = "output"
            _validate_result(admission.tool, result)
            return result
        except (PersonalAuthorizationRequired, PersonalInventoryRefreshRequired, PersonalRenewalTemporary):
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
