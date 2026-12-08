from typing import Annotated, Literal, Never
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response

from umbod.core.skills.configuration import (
    ConfiguredSkillSource,
    SkillSourceConfigurationFailure,
    SkillSourceDefinition,
    SkillSourceVersionConflict,
)
from umbod.core.skills.ports import SkillSourceConfigurationStore

from .dependencies import get_skill_source_store
from .models import (
    ConflictResponse,
    ReplaceGitHubSourceRequest,
    SkillSourceList,
    SkillSourceResponse,
    SkillSourceType,
    SkillSourceTypeList,
    SourceFailureResponse,
    ValidationFailureResponse,
)
from .route_policy import SkillSourceRoute

router = APIRouter(
    tags=["skill-sources"],
    route_class=SkillSourceRoute,
    responses={
        401: {"description": "Administrator authentication required"},
        403: {"description": "Request forbidden"},
        500: {"model": SourceFailureResponse, "description": "Unexpected failure"},
    },
)
_VALIDATION = {
    "model": ValidationFailureResponse,
    "description": "Invalid source request",
}
_UNAVAILABLE = {
    "model": SourceFailureResponse,
    "description": "Source storage unavailable",
}
_NOT_FOUND = {"model": SourceFailureResponse, "description": "Source not found"}
Store = Annotated[SkillSourceConfigurationStore, Depends(get_skill_source_store)]

_FAILURE_STATUS = {
    SkillSourceConfigurationFailure.NOT_FOUND: 404,
    SkillSourceConfigurationFailure.TYPE_CHANGE: 409,
    SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE: 503,
}


def _raise_failure(failure: SkillSourceConfigurationFailure) -> Never:
    raise HTTPException(status_code=_FAILURE_STATUS[failure], detail={"code": failure})


def _source_response(
    outcome: ConfiguredSkillSource | SkillSourceConfigurationFailure,
) -> SkillSourceResponse:
    if isinstance(outcome, SkillSourceConfigurationFailure):
        _raise_failure(outcome)
    return SkillSourceResponse.from_configured(outcome)


@router.get("/skill-source-types")
async def list_skill_source_types() -> SkillSourceTypeList:
    return SkillSourceTypeList(items=(SkillSourceType(type="github"),))


@router.post(
    "/skill-sources",
    status_code=201,
    responses={
        201: {
            "headers": {
                "Location": {
                    "description": "URI of the new source",
                    "schema": {"type": "string", "format": "uri-reference"},
                }
            }
        },
        422: _VALIDATION,
        503: _UNAVAILABLE,
    },
)
async def create_skill_source(
    source: Annotated[SkillSourceDefinition, Body()],
    request: Request,
    response: Response,
    store: Store,
) -> SkillSourceResponse:
    created = _source_response(await store.create(source))
    response.headers["Location"] = request.url_for(
        "get_skill_source", source_id=str(created.id)
    ).path
    return created


@router.post(
    "/skill-sources/validate",
    responses={422: _VALIDATION},
    summary="Validate skill source configuration",
    description="Checks configuration rules without saving the source or contacting GitHub.",
)
async def validate_skill_source(
    source: Annotated[SkillSourceDefinition, Body()],
) -> Literal[True]:
    return True


@router.get("/skill-sources", responses={503: _UNAVAILABLE})
async def list_skill_sources(store: Store) -> SkillSourceList:
    result = await store.list_sources()
    if isinstance(result, SkillSourceConfigurationFailure):
        _raise_failure(result)
    return SkillSourceList(
        items=tuple(SkillSourceResponse.from_configured(item) for item in result)
    )


@router.get(
    "/skill-sources/{source_id}",
    responses={404: _NOT_FOUND, 422: _VALIDATION, 503: _UNAVAILABLE},
)
async def get_skill_source(source_id: UUID, store: Store) -> SkillSourceResponse:
    return _source_response(await store.get(source_id))


@router.put(
    "/skill-sources/{source_id}",
    responses={
        404: _NOT_FOUND,
        409: {
            "model": ConflictResponse,
            "description": "Stale version or source type change",
        },
        422: _VALIDATION,
        503: _UNAVAILABLE,
    },
)
async def replace_skill_source(
    source_id: UUID,
    source: Annotated[ReplaceGitHubSourceRequest, Body(discriminator="type")],
    store: Store,
) -> SkillSourceResponse:
    outcome = await store.replace(
        source_id, source.expected_configuration_version, source.definition()
    )
    if isinstance(outcome, SkillSourceVersionConflict):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "skill_source_version_conflict",
                "current_configuration_version": outcome.current_configuration_version,
            },
        )
    return _source_response(outcome)
