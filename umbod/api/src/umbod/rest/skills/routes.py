from typing import Annotated, Literal, Never
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from pydantic import BeforeValidator

from umbod.core.skills.configuration import (
    ConfigurationVersion,
    ConfiguredSkillSource,
    SkillSourceConfigurationFailure,
    SkillSourceDefinition,
    SkillSourceVersionConflict,
)
from umbod.core.skills.ports import (
    SkillSourceAccessChecker,
    SkillSourceConfigurationStore,
)
from umbod.core.skills.sources import SkillSourceReadFailure

from umbod.rest.pagination import PAGE_PARAMETERS, CollectionPage, Complete, Paging, PaginationError

from .dependencies import get_skill_source_access_checker, get_skill_source_store
from .models import (
    ConflictResponse,
    RepositoryAccessFailureResponse,
    ReplaceGitHubSourceRequest,
    SkillSourceList,
    SkillSourceResponse,
    SourceFailureResponse,
    ValidationFailureResponse,
)
from .route_policy import SkillSourceRoute, raise_read_failure
from .source_types import SKILL_SOURCE_TYPES, SkillSourceTypeList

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
_ACCESS_RESPONSES = {
    422: {
        "model": ValidationFailureResponse | RepositoryAccessFailureResponse,
        "description": "Invalid configuration or unreadable repository location",
    },
    502: {
        "model": RepositoryAccessFailureResponse,
        "description": "GitHub unavailable",
    },
    503: {
        "model": RepositoryAccessFailureResponse,
        "description": "GitHub rate limited",
    },
    504: {"model": RepositoryAccessFailureResponse, "description": "GitHub timed out"},
}
_WRITE_ACCESS_RESPONSES = {
    **_ACCESS_RESPONSES,
    503: {
        "model": SourceFailureResponse | RepositoryAccessFailureResponse,
        "description": "Source storage unavailable or GitHub rate limited",
    },
}
Store = Annotated[SkillSourceConfigurationStore, Depends(get_skill_source_store)]
AccessChecker = Annotated[
    SkillSourceAccessChecker, Depends(get_skill_source_access_checker)
]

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


async def _verify_access(
    source: SkillSourceDefinition, checker: SkillSourceAccessChecker
) -> Literal[True]:
    result = await checker.verify_access(source.config)
    if isinstance(result, SkillSourceReadFailure):
        raise_read_failure(result)
    return result


def _raise_version_conflict(current_version: int) -> Never:
    raise HTTPException(
        status_code=409,
        detail={
            "code": "skill_source_version_conflict",
            "current_configuration_version": current_version,
        },
    )


@router.get("/skill-source-types")
async def list_skill_source_types() -> SkillSourceTypeList:
    return SKILL_SOURCE_TYPES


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
        **_WRITE_ACCESS_RESPONSES,
    },
)
async def create_skill_source(
    source: Annotated[SkillSourceDefinition, Body()],
    request: Request,
    response: Response,
    store: Store,
    checker: AccessChecker,
) -> SkillSourceResponse:
    await _verify_access(source, checker)
    created = _source_response(await store.create(source))
    response.headers["Location"] = request.url_for(
        "get_skill_source", source_id=str(created.id)
    ).path
    return created


@router.post(
    "/skill-sources/validate",
    responses=_ACCESS_RESPONSES,
    summary="Validate skill source configuration and access",
    description="Verifies read access to the configured GitHub repository, ref, and directory without saving or importing skills.",
)
async def validate_skill_source(
    source: Annotated[SkillSourceDefinition, Body()], checker: AccessChecker
) -> Literal[True]:
    return await _verify_access(source, checker)


@router.get(
    "/skill-sources", openapi_extra=PAGE_PARAMETERS,
    responses={
        422: {"model": PaginationError | ValidationFailureResponse, "description": "Invalid source list request"},
        503: _UNAVAILABLE,
    },
)
async def list_skill_sources(store: Store, paging: Paging) -> CollectionPage[SkillSourceResponse] | SkillSourceList:
    result = await store.list_sources()
    if isinstance(result, SkillSourceConfigurationFailure):
        _raise_failure(result)
    items = tuple(SkillSourceResponse.from_configured(item) for item in result)
    page = paging.select(items, "admin.skill-sources", parent="", caller="admin")
    return SkillSourceList(items=items) if isinstance(page, Complete) else page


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
        **_WRITE_ACCESS_RESPONSES,
    },
)
async def replace_skill_source(
    source_id: UUID,
    source: Annotated[ReplaceGitHubSourceRequest, Body(discriminator="type")],
    store: Store,
    checker: AccessChecker,
) -> SkillSourceResponse:
    current = await store.get(source_id)
    if isinstance(current, SkillSourceConfigurationFailure):
        _raise_failure(current)
    version = source.expected_configuration_version
    if current.configuration_version != version:
        _raise_version_conflict(current.configuration_version)
    definition = source.definition()
    await _verify_access(definition, checker)
    outcome = await store.replace(source_id, version, definition)
    if isinstance(outcome, SkillSourceVersionConflict):
        _raise_version_conflict(outcome.current_configuration_version)
    return _source_response(outcome)


def _parse_revision(value: object) -> object:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    return value


@router.delete(
    "/skill-sources/{source_id}",
    status_code=204,
    description="Permanently remove the source and its pending and published snapshots.",
    responses={
        404: _NOT_FOUND,
        409: {"model": ConflictResponse, "description": "Stale version"},
        422: _VALIDATION,
        503: _UNAVAILABLE,
    },
)
async def delete_skill_source(
    source_id: UUID,
    expected_configuration_version: Annotated[
        ConfigurationVersion, BeforeValidator(_parse_revision), Query()
    ],
    store: Store,
) -> Response:
    outcome = await store.delete(source_id, expected_configuration_version)
    if isinstance(outcome, SkillSourceConfigurationFailure):
        _raise_failure(outcome)
    if isinstance(outcome, SkillSourceVersionConflict):
        _raise_version_conflict(outcome.current_configuration_version)
    return Response(status_code=204)
