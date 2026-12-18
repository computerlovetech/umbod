from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import ConfigDict, model_validator

from umbod.proxies import Model
from umbod.core.groups import (
    Group, GroupIdentifier, GroupInUse, GroupManagementService, RegisterGroup,
    RegisterGroupMetadata, UpdateGroupMetadata, GroupNotFound, GroupRevisionConflict,
)
from umbod.core.groups.models import GroupLabel, GroupDescription
from umbod.rest.pagination import PAGE_PARAMETERS, PAGE_RESPONSES, CollectionPage, Complete, Paging
from .deletion import delete_group_with_policy
from .deps import get_group_management


class GroupListResponse(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    groups: tuple[Group, ...]


class RegisterGroupRequest(RegisterGroup):
    label: GroupLabel = ""
    description: GroupDescription = ""

    @model_validator(mode="before")
    @classmethod
    def normalize_metadata_label(cls, value: object) -> object:
        if isinstance(value, dict) and "label" not in value and value.get("description"):
            return {**value, "label": value.get("group_id")}
        return value

    def command(self) -> RegisterGroupMetadata | RegisterGroup:
        if "label" not in self.model_fields_set:
            return RegisterGroup(group_id=self.group_id)
        return RegisterGroupMetadata(
            group_id=self.group_id, label=self.label, description=self.description,
        )


class UpdateGroupRequest(UpdateGroupMetadata):
    group_id: str


router = APIRouter(prefix="/groups", tags=["groups"])


@router.get("", openapi_extra=PAGE_PARAMETERS, responses=PAGE_RESPONSES)
async def list_groups(
    management: Annotated[GroupManagementService, Depends(get_group_management)],
    paging: Paging,
) -> CollectionPage[Group] | GroupListResponse:
    groups = await management.list_groups()
    page = paging.select(groups, "admin.groups", parent="", caller="admin")
    return GroupListResponse(groups=groups) if isinstance(page, Complete) else page


@router.post("", status_code=204)
async def register_group(
    request: RegisterGroupRequest,
    management: Annotated[GroupManagementService, Depends(get_group_management)],
) -> Response:
    command = request.command()
    if isinstance(command, RegisterGroupMetadata):
        await management.register_group_metadata(command)
    else:
        await management.register_group(command)
    return Response(status_code=204)


@router.put("")
async def update_group_request(
    request: UpdateGroupRequest,
    management: Annotated[GroupManagementService, Depends(get_group_management)],
) -> Group:
    metadata = UpdateGroupMetadata.model_validate(request.model_dump(exclude={"group_id"}))
    result = await management.update_group_metadata(request.group_id, metadata)
    if isinstance(result, GroupNotFound):
        raise HTTPException(status_code=404, detail="Group not found")
    if isinstance(result, GroupRevisionConflict):
        raise HTTPException(status_code=409, detail="Group metadata revision is stale")
    return result


@router.delete("", status_code=204)
async def delete_group_request(
    request: GroupIdentifier,
    management: Annotated[GroupManagementService, Depends(get_group_management)],
) -> Response:
    result = await delete_group_with_policy(request.group_id, management)
    if isinstance(result, GroupInUse):
        raise HTTPException(status_code=409, detail=result.message)
    return Response(status_code=204)
