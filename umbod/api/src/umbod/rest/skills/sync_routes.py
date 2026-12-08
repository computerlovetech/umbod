from datetime import UTC, datetime
from typing import Annotated, Never
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from umbod.core.skills.ports import SkillSnapshotStore
from umbod.core.skills.sources import SkillImportConflict, SkillSourceReadFailure
from umbod.core.skills.sync import SkillSync

from .dependencies import get_skill_snapshot_store, get_skill_sync
from .models import ValidationFailureResponse
from .route_policy import SkillSourceRoute
from .sync_models import (
    PrepareSkillSyncRequest,
    PublishedSkillSyncResponse,
    SkillSyncFailureResponse,
    SkillSyncPreviewResponse,
    SkillSyncStatusResponse,
)

router = APIRouter(
    prefix="/skill-sources/{source_id}/sync",
    tags=["skill-sources"],
    route_class=SkillSourceRoute,
    responses={
        401: {"description": "Administrator authentication required"},
        403: {"description": "Request forbidden"},
        404: {"model": SkillSyncFailureResponse},
        500: {"model": SkillSyncFailureResponse},
        503: {"model": SkillSyncFailureResponse},
    },
)
Store = Annotated[SkillSnapshotStore, Depends(get_skill_snapshot_store)]
Sync = Annotated[SkillSync, Depends(get_skill_sync)]
_CONFLICT_STATUS = {
    SkillImportConflict.SOURCE_NOT_FOUND: 404,
    SkillImportConflict.STALE_PREVIEW: 409,
    SkillImportConflict.CANDIDATE_NOT_PENDING: 409,
    SkillImportConflict.STORAGE_UNAVAILABLE: 503,
}
_READ_FAILURE_STATUS = {
    SkillSourceReadFailure.SOURCE_UNAVAILABLE: 502,
    SkillSourceReadFailure.UPSTREAM_RATE_LIMITED: 503,
    SkillSourceReadFailure.UPSTREAM_TIMED_OUT: 504,
}


def _raise_failure(failure: SkillImportConflict | SkillSourceReadFailure) -> Never:
    if isinstance(failure, SkillImportConflict):
        status = _CONFLICT_STATUS[failure]
    else:
        status = _READ_FAILURE_STATUS.get(failure, 422)
    raise HTTPException(status_code=status, detail={"code": failure.value})


@router.get("")
async def get_skill_sync_status(
    source_id: UUID, store: Store
) -> SkillSyncStatusResponse:
    state = await store.read_source_state(str(source_id))
    if state is None:
        _raise_failure(SkillImportConflict.SOURCE_NOT_FOUND)
    if isinstance(state, SkillImportConflict):
        _raise_failure(state)
    return SkillSyncStatusResponse.from_state(state)


@router.post(
    "/previews",
    responses={
        409: {"model": SkillSyncFailureResponse},
        422: {"model": ValidationFailureResponse | SkillSyncFailureResponse},
        502: {"model": SkillSyncFailureResponse},
        504: {"model": SkillSyncFailureResponse},
    },
)
async def prepare_skill_sync(
    source_id: UUID, command: PrepareSkillSyncRequest, sync: Sync
) -> SkillSyncPreviewResponse:
    preview = await sync.prepare(str(source_id), command.expected_configuration_version)
    if isinstance(preview, SkillImportConflict | SkillSourceReadFailure):
        _raise_failure(preview)
    return SkillSyncPreviewResponse.from_preview(preview, datetime.now(UTC))


@router.post(
    "/previews/{candidate_id}/publish",
    responses={
        409: {"model": SkillSyncFailureResponse},
        422: {"model": ValidationFailureResponse},
    },
)
async def publish_skill_sync(
    source_id: UUID, candidate_id: UUID, store: Store
) -> PublishedSkillSyncResponse:
    outcome = await store.approve_candidate(str(source_id), str(candidate_id))
    if isinstance(outcome, SkillImportConflict):
        _raise_failure(outcome)
    return PublishedSkillSyncResponse.from_snapshot(outcome)
