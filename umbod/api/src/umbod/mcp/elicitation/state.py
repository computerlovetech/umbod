import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Annotated, Literal, Protocol

from pydantic import ConfigDict, Field, ValidationError

from umbod.core.callers import CallerContext
from umbod.proxies import Model, PydanticModel


class ConfirmationDecision(Enum):
    APPROVED = "approved"
    DENIED = "denied"


@dataclass(frozen=True)
class ConfirmationOperation:
    tool_name: str
    purpose: str
    request_key: str
    nonce_prefix: str


type CallerBinding = CallerContext | Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class ConfirmationCaller(Protocol):
    @property
    def caller(self) -> CallerBinding: ...


class ConfirmationState[Command: PydanticModel](Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    purpose: str
    caller: CallerBinding
    client_id: str
    command: Command
    expires_at: int
    nonce: str


class ConfirmationStateCodec:
    def __init__(
        self, clock: Callable[[], float], random_token: Callable[[], str],
    ) -> None:
        self._clock = clock
        self._random_token = random_token

    def mint[Command: PydanticModel](
        self, caller: ConfirmationCaller, command: Command, client_id: str, operation: ConfirmationOperation,
    ) -> str:
        return ConfirmationState[type(command)](
            purpose=operation.purpose,
            caller=caller.caller,
            client_id=client_id,
            command=command,
            expires_at=int(self._clock()) + 300,
            nonce=f"{operation.nonce_prefix}:{self._random_token()}",
        ).model_dump_json()

    def verify[State: ConfirmationState](
        self,
        token: str,
        caller: ConfirmationCaller,
        command: PydanticModel,
        client_id: str,
        operation: ConfirmationOperation,
        *,
        state_type: type[State],
    ) -> State | Literal[ConfirmationDecision.DENIED]:
        try:
            state = state_type.model_validate_json(token)
        except ValidationError:
            return ConfirmationDecision.DENIED
        prefix = f"{operation.nonce_prefix}:"
        if (
            state.purpose != operation.purpose
            or not state.nonce.startswith(prefix)
            or len(state.nonce) <= len(prefix)
            or state.caller != caller.caller
            or state.client_id != client_id
            or self._clock() >= state.expires_at
            or _command_binding(state.command) != _command_binding(command)
        ):
            return ConfirmationDecision.DENIED
        return state


def _command_binding(command: PydanticModel) -> str:
    return json.dumps(command.model_dump(mode="json"), sort_keys=True)
