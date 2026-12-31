from typing import Annotated

from fastapi import APIRouter, Depends

from umbod.core.permissions import AssignablePermissionCatalog
from umbod.rest.mcp_permissions.assignable_reads import (
    PreparedAssignableCatalogs,
    PreparedAssignableState,
    get_assignable_read_state,
    get_prepared_assignable_catalogs,
)
from umbod.rest.mcp_permissions.dependencies import get_assignable_permission_catalog
from umbod.rest.mcp_permissions.mappers import assignable_permission_targets_response
from umbod.rest.mcp_permissions.schemas import AssignablePermissionTargetsResponse
from umbod.rest.mcp_permissions.target_grant_routes import router as target_grant_router


router = APIRouter(tags=["permissions"])
router.include_router(target_grant_router)


@router.get("/assignable-targets")
async def list_assignable_permission_targets(
    catalog: Annotated[
        AssignablePermissionCatalog, Depends(get_assignable_permission_catalog)
    ],
    prepared: Annotated[PreparedAssignableCatalogs, Depends(get_prepared_assignable_catalogs)],
    state: Annotated[PreparedAssignableState, Depends(get_assignable_read_state)],
) -> AssignablePermissionTargetsResponse:
    return assignable_permission_targets_response(
        await catalog.list_assignable_targets(), prepared.connector_icons, state,
    )
