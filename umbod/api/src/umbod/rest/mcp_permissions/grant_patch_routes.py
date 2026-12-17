from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from umbod.core.administrator import AdministratorAccessDenied
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.grant_assignments import (
    AdministratorGrantWriteFailure,
    AdministratorGrantWriteResult,
    GroupGrantAssignment,
)
from umbod.core.filesystem.namespaces import (
    NamespaceGroupAccessChange,
    NamespaceGroupAccessResult,
)
from umbod.core.groups.models import GroupInstance, GroupInstanceId
from umbod.core.permissions.domain import ConnectorPermissionPatchResult
from umbod.core.skills.grants import SkillAction, SkillResource
from umbod.proxies import Model
from umbod.rest.skills.models import SourceFailureResponse, ValidationFailureResponse
from umbod.rest.skills.route_policy import SkillSourceRoute

from .grant_headers import require_group_instance
from .grant_patch_dependencies import (
    AuthorizedGroupGrantPatch,
    GroupGrantOperations,
    authorize_group_grant_patch,
    get_group_grant_operations,
)
from .grant_patch_models import (
    GroupGrantPatchRequest,
    NamespaceGrantPatch,
    SkillGrantPatch,
)


type PatchResult = (
    AdministratorGrantWriteResult
    | ConnectorPermissionPatchResult
    | NamespaceGroupAccessResult
)

type PatchFailureCode = Literal[
    "group_instance_changed",
    "skill_not_published",
    "publication_not_current",
    "connector_not_found",
    "connector_capability_not_found",
    "invalid_provider_key",
    "direct_tools_required",
    "tool_exposure_revision_conflict",
    "unknown_group",
    "duplicate_target",
    "filesystem_policy_stale",
    "filesystem_policy_conflict",
    "filesystem_policy_unavailable",
    "unsupported_resource_kind",
    "storage_unavailable",
]

_FAILURE_STATUS: dict[PatchFailureCode, int] = {
    "group_instance_changed": 409,
    "skill_not_published": 404,
    "publication_not_current": 409,
    "connector_not_found": 404,
    "connector_capability_not_found": 404,
    "invalid_provider_key": 422,
    "direct_tools_required": 422,
    "tool_exposure_revision_conflict": 409,
    "unknown_group": 422,
    "duplicate_target": 422,
    "filesystem_policy_stale": 409,
    "filesystem_policy_conflict": 409,
    "filesystem_policy_unavailable": 503,
    "unsupported_resource_kind": 422,
    "storage_unavailable": 503,
}


class GroupGrantPatchFailureDetail(Model):
    code: PatchFailureCode


class GroupGrantPatchFailureResponse(Model):
    detail: GroupGrantPatchFailureDetail


router = APIRouter(route_class=SkillSourceRoute)


async def _apply_patch(
    operations: GroupGrantOperations,
    administrator: AdministratorPrincipal,
    group: GroupInstance,
    request: GroupGrantPatchRequest,
) -> PatchResult:
    if isinstance(request, SkillGrantPatch):
        assignment = GroupGrantAssignment[SkillResource, SkillAction](
            resource=request.skill(), action=request.action
        )
        change = (
            operations.skills.grant
            if request.operation == "grant"
            else operations.skills.revoke
        )
        return await change(administrator, group, assignment)
    if isinstance(request, NamespaceGrantPatch):
        command = NamespaceGroupAccessChange(
            namespace_id=request.resource.namespace_id,
            expected_revision=request.expected_revision,
            access=request.access,
        )
        return await operations.policies.set_namespace_access(
            administrator, group, command
        )
    return await operations.policies.patch_connector_permissions(
        administrator, group, request.patch()
    )


@router.patch(
    "/group-grants",
    status_code=204,
    description=(
        "Change a registered group's skill, connector, connector capability, or shared namespace grants. "
        "Connector grants and group exposure overrides apply atomically. Namespace access is a whole bundle for one group and requires the current namespace policy revision. "
        "Obtain the Group-Instance header from the group-grant catalogue before editing."
    ),
    responses={
        401: {"description": "Administrator authentication required"},
        403: {"description": "Request forbidden"},
        404: {
            "model": GroupGrantPatchFailureResponse,
            "description": "Skill or connector target not found",
        },
        409: {
            "model": GroupGrantPatchFailureResponse,
            "description": "Group instance, publication, tool exposure, or namespace policy conflict",
        },
        422: {
            "model": ValidationFailureResponse | GroupGrantPatchFailureResponse,
            "description": "Invalid request or unsupported resource kind",
        },
        500: {"model": SourceFailureResponse, "description": "Unexpected failure"},
        503: {
            "model": GroupGrantPatchFailureResponse,
            "description": "Grant storage or namespace policy unavailable",
        },
    },
)
async def patch_group_grant(
    group_id: Annotated[str, Query(pattern=r"\S")],
    patch: Annotated[AuthorizedGroupGrantPatch, Depends(authorize_group_grant_patch)],
    instance_id: Annotated[GroupInstanceId, Depends(require_group_instance)],
    operations: Annotated[GroupGrantOperations, Depends(get_group_grant_operations)],
) -> Response:
    group = GroupInstance(group_id=group_id, instance_id=instance_id)
    try:
        result = await _apply_patch(
            operations, patch.administrator, group, patch.request
        )
    except AdministratorAccessDenied:
        raise HTTPException(status_code=403, detail="Forbidden") from None
    if result != "applied":
        code = GroupGrantPatchFailureDetail(
            code="group_instance_changed"
            if result is AdministratorGrantWriteFailure.GROUP_NOT_FOUND
            else result.value
        ).code
        raise HTTPException(status_code=_FAILURE_STATUS[code], detail={"code": code})
    return Response(status_code=204)
