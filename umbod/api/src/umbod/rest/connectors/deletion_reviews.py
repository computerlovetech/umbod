from typing import Annotated, Literal, Self

from fastapi import Depends, HTTPException, Request
from pydantic import ConfigDict, Field, model_validator

from umbod.core.administrator.connector_deletion import DeletionRejected
from umbod.core.administrator.deletion_reviews import Review
from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.review_descriptors import DELETION
from umbod.rest.action_reviews import (
    STORAGE_ERRORS, Actor, Reviews, read_review_body, review_request_schema, review_router,
)
from umbod.rest.proxies import Model

from .portable.setup_errors import setup_not_found, setup_unavailable
from .review_shell import require_workspace_origin


class PrepareReview(Model):
    model_config = ConfigDict(extra="forbid", strict=True)
    connector_kind: Literal["downstream_mcp", "portable"]
    connector_id: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.connector_kind == "portable":
            managed_id_from_permission_id(self.connector_id)
        elif (
            self.connector_id.lower().startswith("portable:")
            or self.connector_id != self.connector_id.strip()
            or not self.connector_id.isprintable()
        ):
            raise ValueError("Invalid downstream connector identity")
        return self


router = review_router(DELETION, "delete_connector", Review)


async def read_preparation(request: Request) -> PrepareReview:
    return await read_review_body(request, PrepareReview, 4096)


@router.post("", dependencies=[Depends(require_workspace_origin)], openapi_extra=review_request_schema(PrepareReview))
async def prepare_review(
    actor: Actor,
    target: Annotated[PrepareReview, Depends(read_preparation)], reviews: Reviews,
) -> Review:
    try:
        result = await reviews.prepare_workspace(target.connector_kind, target.connector_id, actor)
    except STORAGE_ERRORS:
        raise setup_unavailable() from None
    if result is DeletionRejected.MISSING:
        raise setup_not_found()
    if isinstance(result, DeletionRejected):
        raise HTTPException(409, detail={"code": result.value})
    return result
