from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from umbod.core.skills.grant_catalogue import (
    SkillGrantCatalogue,
    SkillGrantCatalogueFailure,
    SkillGrantCatalogueReader,
)
from umbod.proxies import Model

from .dependencies import get_skill_grant_catalogue_reader
from .models import SourceFailureResponse, ValidationFailureResponse
from .route_policy import SkillSourceRoute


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
    reader: Annotated[
        SkillGrantCatalogueReader, Depends(get_skill_grant_catalogue_reader)
    ],
) -> SkillGrantCatalogue:
    result = await reader.list_for_group(group_id)
    if isinstance(result, SkillGrantCatalogueFailure):
        status = 404 if result is SkillGrantCatalogueFailure.GROUP_NOT_FOUND else 503
        raise HTTPException(status_code=status, detail={"code": result})
    return result
