from typing import Literal
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.deletion_reviews import Review
from umbod.core.responses import RetryAdvice
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import inspect
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import operation_rejected


class ReadInteraction(OperationInput):
    operation: Literal["read_interaction"] = Field(description="Read a connector deletion review or receipt without acting.")
    interaction_id: UUID = Field(description="The interaction_id issued for delete_connector on this instance.")


async def read_interaction(
    services: AdministratorServices, principal: AdministratorPrincipal, request: ReadInteraction,
) -> Review:
    services.deletion.confirmation.access.require(principal)
    review = await services.deletion.reviews.inspect(request.interaction_id)
    if review is None:
        operation_rejected_before_work()
        raise operation_rejected(
            "interaction_not_found", "No review found. Check the interaction_id and instance. Do not retry deletion.",
            RetryAdvice.NEVER,
        )
    return review


OPERATIONS = (
    inspect(read_interaction, "Read delete_connector status and receipt by interaction_id. Never approves or executes."),
)
