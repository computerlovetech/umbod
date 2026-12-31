from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from pydantic import Field

from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem.authorization.binding import ManagedBinding
from umbod.core.filesystem.authorization.managed import FilesystemCaller
from umbod.mcp.elicitation import ConfirmationDecision, ConfirmationOperation, ConfirmationUnavailable
from umbod.mcp.elicitation.state import ConfirmationState, ConfirmationStateCodec

from .models import DeleteFileCommand
from .ports import FileDeletionApproval


FILE_DELETION_CONFIRMATION = ConfirmationOperation(
    tool_name="filesystem_delete_file",
    purpose="filesystem_delete_file:v2",
    request_key="filesystem_delete_approval",
    nonce_prefix="filesystem-delete",
)


@dataclass(frozen=True, slots=True)
class ManagedApprovalCaller:
    caller: str


def approval_caller(caller: FilesystemCaller) -> CallerSnapshot | ManagedApprovalCaller:
    if isinstance(caller, CallerSnapshot):
        return caller
    binding = ManagedBinding.capture(caller)
    return ManagedApprovalCaller("sha256:" + sha256(binding.model_dump_json().encode()).hexdigest())


class FileDeletionApprovalUnavailable(ConfirmationUnavailable):
    pass


class FileDeletionApprovalState(ConfirmationState[DeleteFileCommand]):
    purpose: Literal["filesystem_delete_file:v2"]
    nonce: str = Field(min_length=1, pattern=r"^filesystem-delete:.+")


class FileDeletionApprovalStateCodec:
    def __init__(
        self, clock: Callable[[], float], random_token: Callable[[], str],
    ) -> None:
        self._codec = ConfirmationStateCodec(clock, random_token)

    def mint(self, caller: FilesystemCaller, command: DeleteFileCommand, client_id: str) -> str:
        return self._codec.mint(approval_caller(caller), command, client_id, FILE_DELETION_CONFIRMATION)

    def verify(
        self, token: str, caller: FilesystemCaller, command: DeleteFileCommand, client_id: str,
    ) -> FileDeletionApprovalState | Literal[FileDeletionApproval.DENIED]:
        state = self._codec.verify(
            token, approval_caller(caller), command, client_id, FILE_DELETION_CONFIRMATION,
            state_type=FileDeletionApprovalState,
        )
        return FileDeletionApproval.DENIED if state is ConfirmationDecision.DENIED else state
