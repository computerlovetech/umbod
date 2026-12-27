from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ConfigDict

from umbod.config import AppConfig
from umbod.core.administrator.skills.ownership import setup_owner
from umbod.core.callers import CallerContext
from umbod.core.skills.configuration import SkillSourceDefinition
from umbod.core.skills.ports import SkillSourceAccessChecker
from umbod.core.skills.setup import SetupFailure, SetupStatus, SkillSourceSetup
from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.proxies import Model
from umbod.rest.authentication.deps import get_caller_context, is_workspace_origin
from umbod.rest.instance_configuration.dependencies import get_app_config

from .dependencies import get_skill_source_access_checker, get_skill_source_setup
from .route_policy import SkillSourceRoute


class Cancellation(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Approval(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: SkillSourceDefinition


def require_owner(
    request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    caller: Annotated[CallerContext, Depends(get_caller_context)],
) -> str:
    if request.scope["query_string"] or not is_workspace_origin(request, config):
        raise HTTPException(404)
    owner = setup_owner(caller)
    if owner is False:
        raise HTTPException(404)
    return owner


SKILL_SETUP_PREFIX = "/skill-source-setups"
router = APIRouter(
    prefix=SKILL_SETUP_PREFIX,
    route_class=SkillSourceRoute,
    tags=["skill source setup"],
    responses={
        404: {"description": "Review not available"},
        409: {"description": "Source changed or review already saved"},
        422: {"description": "Invalid setup or access check failed"},
        503: {"description": "Storage unavailable or save unconfirmed"},
    },
)
Owner = Annotated[str, Depends(require_owner)]
Setup = Annotated[SkillSourceSetup, Depends(get_skill_source_setup)]
Checker = Annotated[SkillSourceAccessChecker, Depends(get_skill_source_access_checker)]

_FAILURE_STATUS = {
    SetupFailure.NOT_FOUND: 404,
    SetupFailure.CHANGED: 409,
    SetupFailure.ALREADY_SAVED: 409,
    SetupFailure.CONFLICT: 409,
    SetupFailure.INVALID: 422,
    SetupFailure.UNAVAILABLE: 503,
    SetupFailure.UNCONFIRMED: 503,
}


def _response(result: SetupStatus | SetupFailure | SkillSourceReadFailure) -> SetupStatus:
    if isinstance(result, SkillSourceReadFailure):
        raise HTTPException(422, detail={"code": "access_check_failed"})
    if isinstance(result, SetupFailure):
        raise HTTPException(_FAILURE_STATUS[result], detail={"code": result.value})
    return result


@router.get("/{setup_id}")
async def review(setup_id: UUID, _owner: Owner, setup: Setup) -> SetupStatus:
    return _response(await setup.status(setup_id))


@router.post("/{setup_id}/approve")
async def approve(
    setup_id: UUID, approval: Approval, owner: Owner, setup: Setup, checker: Checker,
) -> SetupStatus:
    return _response(await setup.approve(owner, setup_id, approval.source, checker))


@router.post("/{setup_id}/cancel")
async def cancel(
    setup_id: UUID, _cancellation: Cancellation, owner: Owner, setup: Setup,
) -> SetupStatus:
    return _response(await setup.cancel(owner, setup_id))
