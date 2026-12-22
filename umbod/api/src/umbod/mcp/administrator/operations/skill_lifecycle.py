from typing import Literal
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.responses import RetryAdvice
from umbod.core.skills.configuration import SkillSourceDefinition
from umbod.core.skills.management import validate_source
from umbod.core.skills.sources import SkillImportConflict, SkillSourceReadFailure
from umbod.core.skills.summaries import PublishedSkillSyncResponse
from umbod.mcp.administrator.operation_inputs import OperationInput, SavedSource
from umbod.mcp.administrator.registry import Interaction, change, inspect
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.administrator.skill_sources import reject_skill_failure
from umbod.mcp.tools.errors import operation_rejected
from umbod.proxies import Model


class ValidateSource(OperationInput):
    operation: Literal["validate_skill_source"] = Field(description="Check read access without saving, importing skills or changing authentication.")
    source: SkillSourceDefinition = Field(description="Non-secret definition matching a type from list_skill_source_types. Never supply keys, tokens or passwords.")


class ValidatedSource(Model):
    accessible: Literal[True]


class PublishSource(SavedSource):
    operation: Literal["publish_skill_source"] = Field(description="Publish an exact reviewed preview and remove grants for skills no longer present.")
    candidate_id: UUID = Field(description="Exact pending candidate_id from preview_skill_source for this source.")


_PUBLISH_RECOVERY = "Check read_skill_source for the published version and commit before taking further action. Do not retry automatically."


async def validate(services: AdministratorServices, principal: AdministratorPrincipal, request: ValidateSource) -> ValidatedSource:
    skills = services.skill_sources
    skills.require(principal)
    async with skills.open_reader() as reader:
        result = await validate_source(request.source, reader)
    if isinstance(result, SkillSourceReadFailure):
        reject_skill_failure(result)
    return ValidatedSource(accessible=True)


async def publish(services: AdministratorServices, principal: AdministratorPrincipal, request: PublishSource) -> PublishedSkillSyncResponse:
    skills = services.skill_sources
    skills.require(principal)
    result = await skills.snapshots.approve_candidate(str(request.source_id), str(request.candidate_id))
    if result is SkillImportConflict.STORAGE_UNAVAILABLE:
        raise operation_rejected(result.value, _PUBLISH_RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY)
    if isinstance(result, SkillImportConflict):
        reject_skill_failure(result)
    return PublishedSkillSyncResponse.from_snapshot(result)


OPERATIONS = (
    inspect(validate, "Check access using the selected source type without saving. Use prepare_skill_source_setup for browser review."),
    change(publish, "Review the preview diff first. Publication replaces the snapshot and prunes grants for removed skills. No source fetch.",
           interaction=Interaction.REVERSIBLE, recovery=_PUBLISH_RECOVERY),
)
