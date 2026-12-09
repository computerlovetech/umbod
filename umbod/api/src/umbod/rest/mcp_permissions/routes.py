from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from umbod.core.groups import GroupInUse, GroupManagementService
from umbod.rest.groups.deletion import delete_group_with_policy
from umbod.rest.groups.deps import get_group_management

from umbod.rest.mcp_permissions.assignable_reads import (
    PreparedAssignableCatalogs,
    get_prepared_assignable_catalogs,
)
from umbod.rest.mcp_permissions.dependencies import (
    get_admin_group_permission_management,
    get_assignable_permission_catalog,
)
from umbod.rest.mcp_permissions.mappers import (
    assignable_permission_targets_response,
    group_permission_response,
    permission_change_or_not_found,
    permission_change_response,
    update_group_permissions_request,
)
from umbod.rest.mcp_permissions.schemas import (
    AssignablePermissionTargetsResponse,
    GroupPermissionListResponse,
    GroupPermissionResponse,
    GroupPermissionSummaryResponse,
    PermissionChangeResponse,
    UpdateGroupPermissionsApiRequest,
)
from umbod.core.permissions import (
    AdminGroupPermissionManagement,
    AssignablePermissionCatalog,
)


router = APIRouter(tags=["permissions"])


@router.get("/assignable-targets")
async def list_assignable_permission_targets(
    catalog: Annotated[
        AssignablePermissionCatalog, Depends(get_assignable_permission_catalog)
    ],
    prepared: Annotated[PreparedAssignableCatalogs, Depends(get_prepared_assignable_catalogs)],
) -> AssignablePermissionTargetsResponse:
    return assignable_permission_targets_response(
        await catalog.list_assignable_targets(), prepared.connector_icons,
    )


@router.get("/groups")
async def list_group_permissions(
    management: Annotated[
        AdminGroupPermissionManagement, Depends(get_admin_group_permission_management)
    ],
) -> GroupPermissionListResponse:
    return GroupPermissionListResponse(
        groups=[
            GroupPermissionSummaryResponse(group_id=summary.group_id)
            for summary in await management.list_group_identifiers()
        ]
    )


@router.get("/group-permissions")
@router.get("/groups/{group_id}")
async def get_group_permissions(
    group_id: str,
    management: Annotated[
        AdminGroupPermissionManagement, Depends(get_admin_group_permission_management)
    ],
) -> GroupPermissionResponse:
    return group_permission_response(await management.list_group_permissions(group_id))


@router.post("/groups/{group_id}", response_model_exclude_defaults=True)
async def register_permission_group(
    group_id: str,
    management: Annotated[
        AdminGroupPermissionManagement, Depends(get_admin_group_permission_management)
    ],
) -> PermissionChangeResponse:
    result = await management.register_permission_group(group_id)
    if result.status == "rejected":
        raise HTTPException(
            status_code=400, detail=result.message or "Permission group was rejected"
        )
    return permission_change_response(result)


@router.delete("/groups/{group_id}", response_model_exclude_defaults=True)
async def delete_permission_group(
    group_id: str,
    groups: Annotated[GroupManagementService, Depends(get_group_management)],
    permissions: Annotated[
        AdminGroupPermissionManagement, Depends(get_admin_group_permission_management)
    ],
) -> PermissionChangeResponse:
    result = await delete_group_with_policy(group_id, groups)
    if isinstance(result, GroupInUse):
        permission_set = await permissions.list_group_permissions(group_id)
        detail = (
            "Remove connector and capability permissions before deleting this group."
            if permission_set.connector_ids or permission_set.capabilities
            else result.message
        )
        raise HTTPException(status_code=409, detail=detail)
    return PermissionChangeResponse(status="applied", group_id=group_id)


@router.put("/group-permissions", response_model_exclude_defaults=True)
@router.put("/groups/{group_id}/permissions", response_model_exclude_defaults=True)
async def update_group_permissions(
    group_id: str,
    request: UpdateGroupPermissionsApiRequest,
    management: Annotated[
        AdminGroupPermissionManagement, Depends(get_admin_group_permission_management)
    ],
) -> PermissionChangeResponse:
    result = await management.update_group_permissions(
        update_group_permissions_request(group_id, request)
    )
    return permission_change_or_not_found(result)
