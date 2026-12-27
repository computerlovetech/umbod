from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import Field

from umbod.core.administrator.grants.assignments import (
    GroupGrantAssignments,
    GrantSelection,
)
from umbod.core.administrator.grants.ports import AdministratorGrantSnapshotReader
from umbod.core.groups.models import GroupInstance
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)
from umbod.proxies import Model

from .dependencies import get_administrator_grant_reader
from .grant_headers import GROUP_INSTANCE_HEADER
from .grant_patch_routes import router as grant_patch_router


router = APIRouter(prefix="/permissions", tags=["permissions"])


class GroupGrantQuery(Model):
    group_id: Annotated[str, Field(description="Exact group identifier")]
    resource_kind: GrantSelection = "all"


@router.get(
    "/group-grants",
    description=(
        "List stored assignments for an exact group ID, not effective access. "
        "An unknown group or a group with no matching assignments returns an empty list."
    ),
    responses={
        200: {
            "headers": {
                GROUP_INSTANCE_HEADER: {
                    "description": "Opaque identity of the registered group instance, when present.",
                    "schema": {"type": "string"},
                }
            }
        },
        503: {"description": "Grant storage unavailable"},
    },
)
async def list_group_grants(
    query: Annotated[GroupGrantQuery, Query()],
    reader: Annotated[
        AdministratorGrantSnapshotReader, Depends(get_administrator_grant_reader)
    ],
    response: Response,
) -> GroupGrantAssignments:
    try:
        snapshot = await reader.read_group_grant_snapshot(
            query.group_id, query.resource_kind
        )
    except PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError:
        raise HTTPException(
            status_code=503, detail={"code": "storage_unavailable"}
        ) from None
    if isinstance(snapshot.group, GroupInstance):
        response.headers[GROUP_INSTANCE_HEADER] = snapshot.group.instance_id
    return snapshot.assignments


router.include_router(grant_patch_router)
