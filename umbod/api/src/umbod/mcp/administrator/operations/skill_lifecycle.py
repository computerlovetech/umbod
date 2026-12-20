import json
from typing import Literal
from uuid import UUID

from mcp.types import InputRequiredResult
from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.responses import RetryAdvice
from umbod.core.skills.configuration import SkillSourceDefinition
from umbod.core.skills.deletion import SourceDeletionFailure
from umbod.core.skills.management import validate_source
from umbod.core.skills.sources import SkillImportConflict, SkillSourceReadFailure
from umbod.core.skills.summaries import PublishedSkillSyncResponse
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change, inspect
from umbod.mcp.administrator.confirmation import CONFIRMATION_UNAVAILABLE_WITH_UI
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.administrator.skill_sources import reject_skill_failure
from umbod.mcp.elicitation import ConfirmationOperation
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import operation_rejected
from umbod.proxies import Model

from .skill_sources import SavedSource, VersionedSource


class ValidateSource(OperationInput):
    operation: Literal["validate_skill_source"] = Field(description="Check read access without saving, importing skills or changing authentication.")
    source: SkillSourceDefinition = Field(description="Non-secret definition matching a type from list_skill_source_types. Never supply keys, tokens or passwords.")


class ValidatedSource(Model):
    accessible: Literal[True]


class PublishSource(SavedSource):
    operation: Literal["publish_skill_source"] = Field(description="Publish an exact reviewed preview and remove grants for skills no longer present.")
    candidate_id: UUID = Field(description="Exact pending candidate_id from preview_skill_source for this source.")


class DeleteSource(VersionedSource):
    operation: Literal["delete_skill_source"] = Field(description="Permanently remove a source, its snapshots and grants after fresh human confirmation.")


class DeletedSource(Model):
    source_id: UUID
    deleted: Literal[True]


_CONFIRM = ConfirmationOperation(
    tool_name="admin_apply", purpose="admin_delete_skill_source:v1",
    request_key="admin_delete_skill_source_approval", nonce_prefix="admin-delete-skill-source",
)
_DELETE_RECOVERY = "Check list_skill_sources and read_skill_source. Never retry deletion automatically."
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


async def delete(
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeleteSource,
) -> DeletedSource | InputRequiredResult:
    skills = services.skill_sources
    skills.require(principal)
    operation_rejected_before_work()
    target = await skills.deletion.prepare(request.source_id, request.expected_configuration_version)
    if isinstance(target, SourceDeletionFailure):
        raise operation_rejected(target.value, _DELETE_RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY)
    decision = await services.confirmation.require(
        principal, target, operation=_CONFIRM, error_prefix="skill_source_deletion",
        prompt=(
            f"Permanently delete skill source {json.dumps(target.name)} with ID {target.source_id} (configuration version {target.configuration_version})? "
            f"This removes its configuration, pending preview ({target.pending}), published snapshot "
            f"(version {target.publication_version}, 0 means unpublished) and {target.grant_count} skill grants. "
            "Users lose access. This does not delete upstream content or saved connections."
        ),
        denial="Skill source deletion requires fresh human approval. The source was not deleted.",
        unavailable=CONFIRMATION_UNAVAILABLE_WITH_UI,
    )
    if isinstance(decision, InputRequiredResult):
        return decision
    skills.require(decision)
    result = await skills.deletion.delete(target)
    if result is SourceDeletionFailure.UNCONFIRMED:
        raise operation_rejected(result.value, _DELETE_RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY)
    if isinstance(result, SourceDeletionFailure):
        operation_rejected_before_work()
        raise operation_rejected(
            result.value, "The source or its dependencies changed. Nothing was deleted. Inspect again before requesting fresh approval.",
            RetryAdvice.AFTER_CORRECTION,
        )
    return DeletedSource(source_id=target.source_id, deleted=True)


OPERATIONS = (
    inspect(validate, "Check access using the selected source type without saving. Use prepare_skill_source_setup for browser review."),
    change(publish, "Review the preview diff first. Publication replaces the snapshot and prunes grants for removed skills. No source fetch.",
           interaction=Interaction.REVERSIBLE, recovery=_PUBLISH_RECOVERY),
    change(delete, "Use the saved ID and current configuration version. Direct human confirmation required. Removes all snapshots and skill grants.",
           interaction=Interaction.CONFIRM, recovery=_DELETE_RECOVERY),
)
