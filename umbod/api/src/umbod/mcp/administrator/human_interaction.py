from dataclasses import dataclass
from functools import partial

from umbod.core.administrator.human_interaction import (
    Eligibility, Fresh, HumanInteractionService, Mechanism, Recovered, Requirement, Started,
)
from umbod.core.callers import CallerSnapshot
from umbod.mcp.elicitation import ConfirmationOperation, ConfirmationUnavailable, McpConfirmation
from umbod.mcp.elicitation.protocol import BoundConfirmation, ConfirmationCall, ConfirmationResult
from umbod.proxies import PydanticModel


def native_eligibility(call: ConfirmationCall) -> Eligibility:
    try:
        session = call.context.session
    except RuntimeError:
        return Eligibility()
    capabilities = session.client_capabilities
    if capabilities is None or capabilities.elicitation is None:
        return Eligibility()
    elicitation = capabilities.elicitation
    form = elicitation.form is not None
    if call.context._is_modern_protocol():
        return Eligibility(form_confirmation=form)
    legacy_form = form or not elicitation.model_fields_set
    return Eligibility(form_confirmation=legacy_form and session.can_send_request is True)


@dataclass(frozen=True, slots=True)
class _NativeLifecycle:
    bound: BoundConfirmation

    async def recover(self) -> Recovered[ConfirmationResult] | Fresh:
        if self.bound.call.is_continuation():
            return Recovered(await self.bound.confirm())
        return Fresh()

    async def start(self, mechanism: Mechanism) -> ConfirmationResult:
        if mechanism is not Mechanism.FORM_CONFIRMATION:
            raise ConfirmationUnavailable()
        return await self.bound.confirm()


@dataclass(frozen=True, slots=True)
class NativeConfirmation:
    confirmation: McpConfirmation
    interactions: HumanInteractionService

    async def confirm(
        self, caller: CallerSnapshot, command: PydanticModel, *, operation: ConfirmationOperation, prompt: str,
    ) -> ConfirmationResult:
        return await self.confirmation.confirm_with_dispatch(
            caller, command, operation=operation, prompt=prompt, dispatch=self._dispatch,
        )

    async def _dispatch(self, bound: BoundConfirmation) -> ConfirmationResult:
        if not bound.client_id.strip():
            raise ConfirmationUnavailable()
        result = await self.interactions.begin(
            Requirement.CONFIRMATION, _NativeLifecycle(bound), partial(native_eligibility, bound.call),
        )
        if isinstance(result, (Recovered, Started)):
            return result.value
        raise ConfirmationUnavailable()
