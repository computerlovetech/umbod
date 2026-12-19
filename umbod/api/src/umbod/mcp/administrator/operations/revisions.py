from typing import Literal
from uuid import UUID

from umbod.mcp.portable_targets import REVISION_GUIDANCE, TARGET_LABELS

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.models import PortableReference
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change, inspect
from umbod.mcp.administrator.revisions import RevisionApplied, RevisionComparison, RevisionStatus
from umbod.mcp.administrator.services import AdministratorServices


class ReadRevisionStatus(OperationInput):
    operation: Literal["read_portable_revision_status"]
    connector: PortableReference = Field(description="Exact portable reference from list_connectors.")


class RevisionPair(OperationInput):
    connector: PortableReference = Field(description="Exact portable reference from read_portable_revision_status.")
    expected_active_revision_id: UUID = Field(description="active_revision_id from the status result.")
    candidate_revision_id: UUID = Field(description="Candidate UUID from the same status result.")


class CompareRevisions(RevisionPair):
    operation: Literal["inspect_portable_revision"]


class ApplyRevision(RevisionPair):
    operation: Literal["apply_portable_revision"]


async def apply_revision(services: AdministratorServices, principal: AdministratorPrincipal, request: ApplyRevision) -> RevisionApplied:
    return await services.portable.revisions.apply(
        principal, request.connector, request.expected_active_revision_id, request.candidate_revision_id,
    )


async def status(services: AdministratorServices, principal: AdministratorPrincipal, request: ReadRevisionStatus) -> RevisionStatus:
    return await services.portable.revisions.status(principal, request.connector)


async def compare(services: AdministratorServices, principal: AdministratorPrincipal, request: CompareRevisions) -> RevisionComparison:
    return await services.portable.revisions.compare(
        principal, request.connector, request.expected_active_revision_id, request.candidate_revision_id,
    )


STATUS = inspect(status, "Read the active revision. A distinct shared draft head is offered only when published and authoring is enabled.")
COMPARE = inspect(compare, f"Compare exact IDs from read_portable_revision_status for tool, configuration, policy and {TARGET_LABELS} changes. "
                  f"Runtime checks are not run. Use the administrator GUI for {TARGET_LABELS} targets.")
APPLY = change(
    apply_revision, "Switch a published portable connector after inspect_portable_revision using the exact same IDs. "
    f"Runs runtime checks. {REVISION_GUIDANCE}",
    interaction=Interaction.REVERSIBLE,
    recovery="Check read_portable_revision_status before retrying. Compare the exact revisions again if the pin has not changed.",
)
