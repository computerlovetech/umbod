from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Literal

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


class FormResponse(Enum):
    ACCEPT = "accept"
    DECLINE = "decline"
    CANCEL = "cancel"
    INVALID = "invalid"

    def decision(self) -> ConfirmationDecision:
        return ConfirmationDecision.APPROVED if self is FormResponse.ACCEPT else ConfirmationDecision.DENIED


def _form_response(action: object, value: object) -> FormResponse:
    if action == "cancel":
        return FormResponse.CANCEL
    if action == "decline" or (action == "accept" and value is False):
        return FormResponse.DECLINE
    if action == "accept" and value is True:
        return FormResponse.ACCEPT
    return FormResponse.INVALID


@dataclass(frozen=True)
class VerifiedResponse:
    consumption: ApprovalNonceConsumption
    answer: FormResponse


class McpConfirmation:
    def __init__(
        self, nonce_store: ApprovalNonceStore, clock: Callable[[], float], random_token: Callable[[], str],
    ) -> None:
        self._nonce_store = nonce_store
        self._state_codec = ConfirmationStateCodec(clock, random_token)

    async def confirm(
        self, caller: CallerSnapshot, command: PydanticModel, *, operation: ConfirmationOperation, prompt: str,
    ) -> ConfirmationDecision | InputRequiredToolResult:
        call = ConfirmationCall.current()
        if not call.is_direct(operation):
            return ConfirmationDecision.DENIED
        access_token = get_access_token()
        if access_token is None or not access_token.client_id:
            raise ConfirmationUnavailable()
        try:
            return await self.confirm_call(
                caller, command, operation=operation, prompt=prompt,
                call=call, client_id=access_token.client_id, response_type=BooleanConfirmation,
            )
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
            verified = self.verify_modern(
                caller, command, operation, client_id, call,
            )
            if verified is ConfirmationDecision.DENIED or not await self._nonce_store.consume(verified.consumption):
                return ConfirmationDecision.DENIED
            return verified.answer.decision()
        if modern:
            challenge = self.challenge(caller, command, operation, client_id)
            return self.request_modern(challenge, operation, prompt)
        response = await self.confirm_legacy(call.context, prompt, response_type)
        return response.decision()

    def challenge(
        self, caller: CallerSnapshot, command: PydanticModel, operation: ConfirmationOperation, client_id: str,
    ) -> str:
        return self._state_codec.mint(caller, command, client_id, operation)

    @staticmethod
    def request_modern(challenge: str, operation: ConfirmationOperation, prompt: str) -> InputRequiredToolResult:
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
                requestState=challenge,
            )
        )

    def verify_modern(
        self,
        caller: CallerSnapshot,
        command: PydanticModel,
        operation: ConfirmationOperation,
        client_id: str,
        call: ConfirmationCall,
    ) -> VerifiedResponse | Literal[ConfirmationDecision.DENIED]:
        state = self._state_codec.verify(
            call.request_state or "", caller, command, client_id, operation, state_type=ConfirmationState[type(command)],
        )
        if state is ConfirmationDecision.DENIED:
            return ConfirmationDecision.DENIED
        return VerifiedResponse(
            ApprovalNonceConsumption(nonce=state.nonce, expires_at=state.expires_at),
            self._classify(operation, call.responses or {}),
        )

    @staticmethod
    def _classify(operation: ConfirmationOperation, responses: InputResponses) -> FormResponse:
        if not isinstance(responses, dict) or set(responses) != {operation.request_key}:
            return FormResponse.INVALID
        response = responses[operation.request_key]
        if not isinstance(response, ElicitResult):
            return FormResponse.INVALID
        content = response.content
        if response.action == "accept" and (not isinstance(content, dict) or set(content) != {"value"}):
            return FormResponse.INVALID
        return _form_response(response.action, content.get("value") if content else None)

    @staticmethod
    async def confirm_legacy(
        context: Context, prompt: str, response_type: type[BooleanConfirmation],
    ) -> FormResponse:
        try:
            response = await context.elicit(prompt, response_type)
        except NoBackChannelError:
            raise ConfirmationUnavailable() from None
        confirmation = getattr(response, "data", None)
        value = confirmation.value if isinstance(confirmation, response_type) else None
        return _form_response(getattr(response, "action", None), value)
