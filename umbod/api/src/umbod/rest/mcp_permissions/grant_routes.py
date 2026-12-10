from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field

from umbod.core.administrator.grant_assignments import GroupGrantAssignments, GrantSelection
from umbod.core.administrator.ports import AdministratorGrantReader
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)
from umbod.proxies import Model

from .dependencies import get_administrator_grant_reader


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
    responses={503: {"description": "Grant storage unavailable"}},
)
async def list_group_grants(
    query: Annotated[GroupGrantQuery, Query()],
    reader: Annotated[AdministratorGrantReader, Depends(get_administrator_grant_reader)],
) -> GroupGrantAssignments:
    try:
        return await reader.list_group_grants(query.group_id, query.resource_kind)
    except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
        raise HTTPException(status_code=503, detail={"code": "storage_unavailable"}) from None
