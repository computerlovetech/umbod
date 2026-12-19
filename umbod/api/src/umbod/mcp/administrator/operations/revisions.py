from typing import Literal
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.models import PortableReference
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import inspect
from umbod.mcp.administrator.revisions import RevisionComparison, RevisionStatus
from umbod.mcp.administrator.services import AdministratorServices


class ReadRevisionStatus(OperationInput):
    operation: Literal["read_portable_revision_status"]
    connector: PortableReference = Field(description="Exact portable reference from list_connectors.")


class CompareRevisions(OperationInput):
    operation: Literal["inspect_portable_revision"]
    connector: PortableReference = Field(description="Exact portable reference from read_portable_revision_status.")
    expected_active_revision_id: UUID = Field(description="active_revision_id from the status result.")
    candidate_revision_id: UUID = Field(description="Candidate UUID from the same status result.")


async def status(services: AdministratorServices, principal: AdministratorPrincipal, request: ReadRevisionStatus) -> RevisionStatus:
    return await services.portable.revisions.status(principal, request.connector)


async def compare(services: AdministratorServices, principal: AdministratorPrincipal, request: CompareRevisions) -> RevisionComparison:
    return await services.portable.revisions.compare(
        principal, request.connector, request.expected_active_revision_id, request.candidate_revision_id,
    )


STATUS = inspect(status, "Read the active revision. A distinct shared draft head is offered only when published and authoring is enabled.")
COMPARE = inspect(compare, "Compare exact IDs from read_portable_revision_status for tool, configuration, policy and HTTP changes. "
                  "Runtime checks are not run. Review and apply in the administrator GUI.")
