from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from umbod.core.callers import CallerContext
from umbod.core.skills.grant_catalogue import (
    SkillGrantCatalogueFailure,
    SkillGrantCatalogueItem,
    SkillGrantCatalogueReader,
)
from umbod.proxies import Model
from umbod.rest.authentication.deps import get_caller_context, is_verified_caller
from umbod.rest.mcp_permissions.grant_headers import (
    GROUP_INSTANCE_DESCRIPTION,
    GROUP_INSTANCE_HEADER,
)

from .dependencies import get_skill_grant_catalogue_reader
from .models import SourceFailureResponse, ValidationFailureResponse
from .route_policy import SkillSourceRoute


class SkillGrantCatalogueResponse(Model):
    group_id: str
    items: tuple[SkillGrantCatalogueItem, ...]


class SkillGrantCatalogueFailureDetail(Model):
    code: SkillGrantCatalogueFailure


class SkillGrantCatalogueFailureResponse(Model):
    detail: SkillGrantCatalogueFailureDetail


router = APIRouter(
    prefix="/permissions",
    tags=["permissions"],
    route_class=SkillSourceRoute,
)


@router.get(
    "/skill-grants",
    description="List skills from the last approved snapshots and their explicit assignments for the registered group. This does not evaluate runtime access.",
    responses={
        200: {
            "headers": {
                GROUP_INSTANCE_HEADER: {
                    "description": f"{GROUP_INSTANCE_DESCRIPTION} Returned to verified administrators.",
                    "schema": {"type": "string"},
                }
            }
        },
        401: {"description": "Administrator authentication required"},
        403: {"description": "Request forbidden"},
        404: {
            "model": SkillGrantCatalogueFailureResponse,
            "description": "Group not found",
        },
        422: {"model": ValidationFailureResponse, "description": "Invalid group query"},
        500: {"model": SourceFailureResponse, "description": "Unexpected failure"},
        503: {
            "model": SkillGrantCatalogueFailureResponse,
            "description": "Skill grant storage unavailable",
        },
    },
)
async def list_skill_grants(
    group_id: Annotated[str, Query(pattern=r"\S")],
    response: Response,
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    reader: Annotated[
        SkillGrantCatalogueReader, Depends(get_skill_grant_catalogue_reader)
    ],
) -> SkillGrantCatalogueResponse:
    result = await reader.list_for_group(group_id)
    if isinstance(result, SkillGrantCatalogueFailure):
        status = 404 if result is SkillGrantCatalogueFailure.GROUP_NOT_FOUND else 503
        raise HTTPException(status_code=status, detail={"code": result})
    if is_verified_caller(caller):
        response.headers[GROUP_INSTANCE_HEADER] = result.group_instance_id
    return SkillGrantCatalogueResponse(group_id=result.group_id, items=result.items)
