from typing import Literal
from uuid import UUID

from fastmcp.server.dependencies import get_context
from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.action_reviews import ActionReview, Review, SkillSourceReview
from umbod.core.responses import RetryAdvice
from umbod.mcp.administrator.human_interaction import review_identity
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import inspect
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.elicitation import ConfirmationUnavailable
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import operation_rejected


class ReadInteraction(OperationInput):
    operation: Literal["read_interaction"] = Field(description="Read a mapping reset or deletion review or receipt without acting.")
    interaction_id: UUID = Field(description="The interaction_id issued for an action review on this instance.")


async def read_interaction(
    services: AdministratorServices, principal: AdministratorPrincipal, request: ReadInteraction,
) -> ActionReview:
    deletion = services.deletion
    deletion.confirmation.access.require(principal)
    try:
        actor, client_id = review_identity(deletion, get_context())
    except ConfirmationUnavailable:
        existing = await deletion.reviews.inspect(request.interaction_id)
        review = existing if isinstance(existing, Review) else None
    else:
        review = await deletion.reviews.inspect_mcp(request.interaction_id, actor, client_id)
    if review is None:
        operation_rejected_before_work()
        raise operation_rejected(
            "interaction_not_found", "No review found. Check the interaction_id and instance. Do not repeat the request.",
            RetryAdvice.NEVER,
        )
    if isinstance(review, SkillSourceReview):
        services.skill_sources.require(principal)
    return review


OPERATIONS = (
    inspect(read_interaction, "Read mapping reset or deletion status and receipt by interaction_id. "
            "Mapping, binding, skill source, namespace and group reviews require the originating administrator and client. Never approves or executes."),
)
