from typing import Literal
from uuid import UUID

from umbod.mcp.sdk_targets import REVISION_GUIDANCE, TARGET_LABELS

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.models import SdkReference
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change, inspect
from umbod.mcp.administrator.revisions import RevisionApplicationResult, RevisionComparison, RevisionStatus
from umbod.mcp.administrator.services import AdministratorServices


class ReadRevisionStatus(OperationInput):
    operation: Literal["read_sdk_revision_status"]
    connector: SdkReference = Field(description="Exact SDK connector reference from list_connectors.")


class RevisionPair(OperationInput):
    connector: SdkReference = Field(description="Exact SDK connector reference from read_sdk_revision_status.")
    expected_active_revision_id: UUID = Field(description="active_revision_id from the status result.")
    candidate_revision_id: UUID = Field(description="Candidate UUID from the same status result.")


class CompareRevisions(RevisionPair):
    operation: Literal["inspect_sdk_revision"]


class ApplyRevision(RevisionPair):
    operation: Literal["apply_sdk_revision"]


async def apply_revision(services: AdministratorServices, principal: AdministratorPrincipal, request: ApplyRevision) -> RevisionApplicationResult:
    return await services.sdk.revisions.apply(
        principal, request.connector, request.expected_active_revision_id, request.candidate_revision_id,
    )


async def status(services: AdministratorServices, principal: AdministratorPrincipal, request: ReadRevisionStatus) -> RevisionStatus:
    return await services.sdk.revisions.status(principal, request.connector)


async def compare(services: AdministratorServices, principal: AdministratorPrincipal, request: CompareRevisions) -> RevisionComparison:
    return await services.sdk.revisions.compare(
        principal, request.connector, request.expected_active_revision_id, request.candidate_revision_id,
    )


STATUS = inspect(status, "Read the active revision and pending installation or eligible shared draft head. Publish the active revision before switching.")
COMPARE = inspect(compare, f"Compare exact IDs from read_sdk_revision_status for capability, upload, connection test, configuration, policy and {TARGET_LABELS} changes. "
                  "Offline only. Resolve blockers first. For direct or browser_review, call apply_sdk_revision with the same IDs.")
APPLY = change(
    apply_revision, "Switch a published SDK connector after inspect_sdk_revision using the exact same IDs. "
    f"Direct application runs runtime checks. Target changes or retained execution access require browser review. {REVISION_GUIDANCE}",
    interaction=Interaction.REVERSIBLE,
    recovery="Check read_sdk_revision_status before retrying. Compare the exact revisions again if the pin has not changed.",
)
