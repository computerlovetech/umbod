from typing import Literal
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.responses import RetryAdvice
from umbod.core.skills.setup import Closed, Pending, Saved, SetupFailure, SetupStatus, SourceProposal
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change, inspect
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.connector_setup_contracts import WaitingOutput
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import operation_rejected


class PrepareSkillSourceSetup(OperationInput):
    operation: Literal["prepare_skill_source_setup"] = Field(description="Propose a new or updated skill source for browser review only.")
    idempotency_key: UUID = Field(description="Fresh UUID for this proposal. Keep it to recover a lost response.")
    proposal: SourceProposal = Field(
        repr=False, description="Complete non-secret source from list_skill_source_types. For updates use source_id and "
        "expected_configuration_version from read_skill_source. Never send keys, passwords or tokens.",
    )


class ReadSkillSourceSetup(OperationInput):
    operation: Literal["read_skill_source_setup"] = Field(description="Check browser review status by setup ID.")
    setup_id: UUID = Field(description="Exact ID returned by prepare_skill_source_setup. Omit idempotency_key.")


class RecoverSkillSourceSetup(OperationInput):
    operation: Literal["read_skill_source_setup"] = Field(description="Recover an uncertain preparation using its original key.")
    idempotency_key: UUID = Field(description="Original preparation UUID. Omit setup_id.")


SkillSetupOutput = WaitingOutput | Saved | Closed
_RECOVERY = (
    "Call admin_inspect read_skill_source_setup with the original idempotency_key. Do not retry automatically. "
    "Never change the proposal under the same key or start over while the outcome is unknown."
)
_CORRECTIONS = {
    SetupFailure.NOT_FOUND: "Setup or source not found. Check the identifier and workspace.",
    SetupFailure.CHANGED: "Read the saved source again before proposing an update.",
    SetupFailure.INVALID: "Check the source definition against list_skill_source_types.",
    SetupFailure.CONFLICT: "This key belongs to a different proposal. Inspect it with read_skill_source_setup.",
}


def _output(result: SetupStatus | SetupFailure, origin: str, *, preparing: bool) -> SkillSetupOutput:
    if isinstance(result, Pending):
        return WaitingOutput(
            setup_id=result.setup_id, status=result.status, expires_at=result.expires_at,
            review_url=f"{origin}/setup/skills/{result.setup_id}",
        )
    if not isinstance(result, SetupFailure):
        return result
    if result in (SetupFailure.UNAVAILABLE, SetupFailure.UNCONFIRMED):
        if preparing:
            raise operation_rejected(result.value, _RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY)
        operation_rejected_before_work()
        raise operation_rejected(result.value, "Try reading setup status later. Do not repeat preparation.", RetryAdvice.AFTER_BACKOFF)
    operation_rejected_before_work()
    raise operation_rejected(result.value, _CORRECTIONS[result], RetryAdvice.AFTER_CORRECTION)


async def prepare(services: AdministratorServices, principal: AdministratorPrincipal, request: PrepareSkillSourceSetup) -> SkillSetupOutput:
    skills = services.skill_sources
    result = await skills.setup.prepare(skills.setup_owner(principal), request.idempotency_key, request.proposal)
    return _output(result, skills.workspace_origin, preparing=True)


async def read(services: AdministratorServices, principal: AdministratorPrincipal, request: ReadSkillSourceSetup) -> SkillSetupOutput:
    skills = services.skill_sources
    skills.require(principal)
    result = await skills.setup.status(request.setup_id)
    return _output(result, skills.workspace_origin, preparing=False)


async def recover(services: AdministratorServices, principal: AdministratorPrincipal, request: RecoverSkillSourceSetup) -> SkillSetupOutput:
    skills = services.skill_sources
    skills.require(principal)
    result = await skills.setup.recover(request.idempotency_key)
    return _output(result, skills.workspace_origin, preparing=False)


RECOVER = inspect(recover, "After a lost response use only the original idempotency_key, not setup_id.")
OPERATIONS = (
    inspect(read, "Use only setup_id after human review. For saved, read_skill_source shows the final configuration; never preview automatically."),
    change(prepare, "Propose non-secret create or update only. Present review_url unchanged for review by a signed-in administrator. "
           "Only the human can save in the browser. No preview or publication. " + _RECOVERY,
           interaction=Interaction.REVERSIBLE, recovery=_RECOVERY),
)
