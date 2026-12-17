from typing import Annotated

from fastapi import APIRouter, Depends

from umbod.core.permissions import AssignablePermissionCatalog
from umbod.rest.mcp_permissions.assignable_reads import (
    ExposureProjection,
    PreparedAssignableCatalogs,
    get_assignable_exposure,
    get_prepared_assignable_catalogs,
)
from umbod.rest.mcp_permissions.dependencies import get_assignable_permission_catalog
from umbod.rest.mcp_permissions.mappers import assignable_permission_targets_response
from umbod.rest.mcp_permissions.schemas import AssignablePermissionTargetsResponse


router = APIRouter(tags=["permissions"])


@router.get("/assignable-targets")
async def list_assignable_permission_targets(
    catalog: Annotated[
        AssignablePermissionCatalog, Depends(get_assignable_permission_catalog)
    ],
    prepared: Annotated[PreparedAssignableCatalogs, Depends(get_prepared_assignable_catalogs)],
    exposure: Annotated[ExposureProjection, Depends(get_assignable_exposure)],
) -> AssignablePermissionTargetsResponse:
    return assignable_permission_targets_response(
        await catalog.list_assignable_targets(), prepared.connector_icons, exposure,
    )
