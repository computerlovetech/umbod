from collections.abc import Callable
from typing import Literal

from pydantic import Field

from umbod.core.callers import CallerSnapshot
from umbod.mcp.elicitation import ConfirmationDecision, ConfirmationOperation, ConfirmationUnavailable
from umbod.mcp.elicitation.state import ConfirmationState, ConfirmationStateCodec

from .models import DeleteFileCommand
from .ports import FileDeletionApproval


FILE_DELETION_CONFIRMATION = ConfirmationOperation(
    tool_name="filesystem_delete_file",
    purpose="filesystem_delete_file:v1",
    request_key="filesystem_delete_approval",
    nonce_prefix="filesystem-delete",
    consume_on_denial=False,
)


class FileDeletionApprovalUnavailable(ConfirmationUnavailable):
    pass


class FileDeletionApprovalState(ConfirmationState[DeleteFileCommand]):
    purpose: Literal["filesystem_delete_file:v1"]
    nonce: str = Field(min_length=1, pattern=r"^filesystem-delete:.+")


class FileDeletionApprovalStateCodec:
    def __init__(
        self, clock: Callable[[], float], random_token: Callable[[], str],
    ) -> None:
        self._codec = ConfirmationStateCodec(clock, random_token)

    def mint(self, caller: CallerSnapshot, command: DeleteFileCommand, client_id: str) -> str:
        return self._codec.mint(caller, command, client_id, FILE_DELETION_CONFIRMATION)

    def verify(
        self, token: str, caller: CallerSnapshot, command: DeleteFileCommand, client_id: str,
    ) -> FileDeletionApprovalState | Literal[FileDeletionApproval.DENIED]:
        state = self._codec.verify(
            token, caller, command, client_id, FILE_DELETION_CONFIRMATION, state_type=FileDeletionApprovalState,
        )
        return FileDeletionApproval.DENIED if state is ConfirmationDecision.DENIED else state
