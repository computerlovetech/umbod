from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial

from fastmcp.server.context import Context
from fastmcp.server.dependencies import get_access_token, get_context
from fastmcp.tools import InputRequiredToolResult
from mcp.shared.exceptions import MCPError, NoBackChannelError
from mcp.types import ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult, InputResponses
from pydantic import ConfigDict

from umbod.core.callers import CallerSnapshot
from umbod.core.invocation import ApprovalNonceConsumption, ApprovalNonceStore
from umbod.proxies import Model, PydanticModel

from .state import ConfirmationDecision, ConfirmationOperation, ConfirmationState, ConfirmationStateCodec


class ConfirmationUnavailable(Exception):
    pass


class BooleanConfirmation(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    value: bool


@dataclass(frozen=True)
class ConfirmationCall:
    context: Context
    method: object
    tool_name: object
    request_state: str | None
    responses: InputResponses | None
    has_continuation_fields: bool

    @classmethod
    def current(cls) -> "ConfirmationCall":
        try:
            context = get_context()
        except RuntimeError:
            raise ConfirmationUnavailable() from None
        request = getattr(context.request_context, "_srctx", None)
        if request is None or context.is_background_task:
            raise ConfirmationUnavailable()
        params = getattr(request, "params", None)
        return cls(
            context=context,
            method=getattr(request, "method", None),
            tool_name=params.get("name") if isinstance(params, Mapping) else None,
            request_state=context.request_state,
            responses=context.input_responses,
            has_continuation_fields=isinstance(params, Mapping)
            and not {"requestState", "inputResponses"}.isdisjoint(params),
        )

    def is_direct(self, operation: ConfirmationOperation) -> bool:
        return self.method == "tools/call" and self.tool_name == operation.tool_name

    def is_continuation(self) -> bool:
        return self.has_continuation_fields or self.request_state is not None or self.responses is not None


type ConfirmationResult = ConfirmationDecision | InputRequiredToolResult


@dataclass(frozen=True, slots=True)
class BoundConfirmation:
    call: ConfirmationCall
    client_id: str
    confirm: Callable[[], Awaitable[ConfirmationResult]]


async def _direct(bound: BoundConfirmation) -> ConfirmationResult:
    return await bound.confirm()


class McpConfirmation:
    def __init__(
        self, nonce_store: ApprovalNonceStore, clock: Callable[[], float], random_token: Callable[[], str],
    ) -> None:
        self._nonce_store = nonce_store
        self._state_codec = ConfirmationStateCodec(clock, random_token)

    async def confirm(
        self, caller: CallerSnapshot, command: PydanticModel, *, operation: ConfirmationOperation, prompt: str,
    ) -> ConfirmationDecision | InputRequiredToolResult:
        return await self.confirm_with_dispatch(
            caller, command, operation=operation, prompt=prompt, dispatch=_direct,
        )

    async def confirm_with_dispatch(
        self, caller: CallerSnapshot, command: PydanticModel, *, operation: ConfirmationOperation, prompt: str,
        dispatch: Callable[[BoundConfirmation], Awaitable[ConfirmationResult]],
    ) -> ConfirmationResult:
        call = ConfirmationCall.current()
        if not call.is_direct(operation):
            return ConfirmationDecision.DENIED
        access_token = get_access_token()
        if access_token is None or not access_token.client_id:
            raise ConfirmationUnavailable()
        confirm = partial(
            self.confirm_call, caller, command, operation=operation, prompt=prompt,
            call=call, client_id=access_token.client_id, response_type=BooleanConfirmation,
        )
        try:
            return await dispatch(BoundConfirmation(call, access_token.client_id, confirm))
        except (MCPError, ValueError):
            raise ConfirmationUnavailable() from None

    async def confirm_call(
        self,
        caller: CallerSnapshot,
        command: PydanticModel,
        *,
        operation: ConfirmationOperation,
        prompt: str,
        call: ConfirmationCall,
        client_id: str,
        response_type: type[BooleanConfirmation],
    ) -> ConfirmationDecision | InputRequiredToolResult:
        if call.tool_name == "execute_code":
            return ConfirmationDecision.DENIED
        modern = call.context._is_modern_protocol()
        if call.is_continuation():
            if not modern or call.request_state is None:
                return ConfirmationDecision.DENIED
            return await self._resume_modern(
                caller, command, operation, client_id, call.request_state, call.responses or {},
            )
        if modern:
            return self._request_modern(caller, command, operation, client_id, prompt)
        return await self._confirm_legacy(call.context, prompt, response_type)

    def _request_modern(
        self, caller: CallerSnapshot, command: PydanticModel, operation: ConfirmationOperation, client_id: str, prompt: str,
    ) -> InputRequiredToolResult:
        return InputRequiredToolResult(
            InputRequiredResult(
                inputRequests={
                    operation.request_key: ElicitRequest(
                        params=ElicitRequestFormParams(
                            message=prompt,
                            requestedSchema={
                                "type": "object",
                                "properties": {"value": {"type": "boolean"}},
                                "required": ["value"],
                            },
                        )
                    )
                },
                requestState=self._state_codec.mint(caller, command, client_id, operation),
            )
        )

    async def _resume_modern(
        self,
        caller: CallerSnapshot,
        command: PydanticModel,
        operation: ConfirmationOperation,
        client_id: str,
        request_state: str,
        responses: InputResponses,
    ) -> ConfirmationDecision:
        state = self._state_codec.verify(
            request_state, caller, command, client_id, operation, state_type=ConfirmationState[type(command)],
        )
        if state is ConfirmationDecision.DENIED:
            return state
        if not await self._nonce_store.consume(
            ApprovalNonceConsumption(nonce=state.nonce, expires_at=state.expires_at)
        ):
            return ConfirmationDecision.DENIED
        return ConfirmationDecision.APPROVED if self._accepted(responses, operation) else ConfirmationDecision.DENIED

    @staticmethod
    def _accepted(responses: InputResponses, operation: ConfirmationOperation) -> bool:
        if not isinstance(responses, dict) or set(responses) != {operation.request_key}:
            return False
        response = responses[operation.request_key]
        return (
            isinstance(response, ElicitResult)
            and response.action == "accept"
            and response.content is not None
            and response.content.get("value") is True
        )

    @staticmethod
    async def _confirm_legacy(
        context: Context, prompt: str, response_type: type[BooleanConfirmation],
    ) -> ConfirmationDecision:
        try:
            response = await context.elicit(prompt, response_type)
        except NoBackChannelError:
            raise ConfirmationUnavailable() from None
        confirmation = getattr(response, "data", None)
        if (
            getattr(response, "action", None) != "accept"
            or not isinstance(confirmation, response_type)
            or confirmation.value is not True
        ):
            return ConfirmationDecision.DENIED
        return ConfirmationDecision.APPROVED
