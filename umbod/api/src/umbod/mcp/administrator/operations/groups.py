from typing import Annotated, Literal

from pydantic import ConfigDict, Field, WithJsonSchema

from umbod.core.administrator.grants.assignments import GrantSelection
from umbod.core.groups.models import (
    Group, GroupDescription, GroupInstance, GroupInstanceId, GroupLabel, GroupRevision, RegisterGroupMetadata, UpdateGroupMetadata,
)
from umbod.mcp.administrator.grants import AdministratorGrantPatch, RegisteredGroupGrants
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change, inspect
from umbod.proxies import Model
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.mcp.administrator.services import AdministratorServices


class ReadGroupGrants(OperationInput):
    operation: Literal["read_group_grants"] = Field(
        description="Read stored assignments and the registration identity needed for patch_group_grant."
    )
    group_id: str = Field(strict=True, pattern=r"\S", description="Exact group ID from list_groups, without trimming.")
    resource_kind: GrantSelection = Field(default="all", description="Filter stored grants by kind, or read all kinds.")


class PatchGroupGrant(OperationInput):
    operation: Literal["patch_group_grant"] = Field(description="Apply one reversible patch to an existing registration.")
    group_id: str = Field(strict=True, pattern=r"\S", description="Exact group ID from read_group_grants, without trimming.")
    instance_id: GroupInstanceId = Field(description="Registration identity from read_group_grants, not the metadata revision.")
    patch: AdministratorGrantPatch = Field(
        description="Grant or revoke skill use, patch connectors, set namespace access or set internal exposure.",
        discriminator="operation",
    )


DescribedGroupLabel = Annotated[
    GroupLabel,
    WithJsonSchema({"type": "string", "maxLength": 200, "pattern": r"\S"}),
    Field(description="Nonblank display label, stored after trimming surrounding whitespace."),
]
DescribedGroupDescription = Annotated[
    GroupDescription, Field(description="Group description. Supply an empty string for no description."),
]


class CreateGroup(RegisterGroupMetadata):
    label: DescribedGroupLabel
    description: DescribedGroupDescription
    operation: Literal["create_group"] = Field(
        description="Create a new Umbod group without granting tool access or changing provider mappings. "
        "An existing exact group ID is rejected."
    )
    group_id: str = Field(pattern=r"\S", description="New nonblank group ID, stored without trimming.")


class UpdateGroup(UpdateGroupMetadata):
    label: DescribedGroupLabel
    description: DescribedGroupDescription
    operation: Literal["update_group"] = Field(
        description="Replace a group's label and description without changing its ID, grants, or mappings."
    )
    group_id: str = Field(description="Exact group ID from list_groups, without trimming.")
    expected_revision: GroupRevision = Field(description="Current revision from list_groups.")


class AppliedGroupPermissions(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    status: Literal["applied"] = "applied"


async def read_grants(
    services: AdministratorServices, principal: AdministratorPrincipal, request: ReadGroupGrants,
) -> RegisteredGroupGrants:
    return await services.grants.read(principal, request.group_id, request.resource_kind)


async def patch_grant(
    services: AdministratorServices, principal: AdministratorPrincipal, request: PatchGroupGrant,
) -> AppliedGroupPermissions:
    group = GroupInstance(group_id=request.group_id, instance_id=request.instance_id)
    await services.grants.patch(principal, group, request.patch)
    return AppliedGroupPermissions(group_id=group.group_id)


async def create(services: AdministratorServices, principal: AdministratorPrincipal, request: CreateGroup) -> Group:
    return await services.groups.create(
        principal, RegisterGroupMetadata(group_id=request.group_id, label=request.label, description=request.description),
    )


async def update(services: AdministratorServices, principal: AdministratorPrincipal, request: UpdateGroup) -> Group:
    return await services.groups.update(
        principal, request.group_id,
        UpdateGroupMetadata(label=request.label, description=request.description, expected_revision=request.expected_revision),
    )


_GROUP_RECOVERY = "Call admin_discover with request.operation list_groups and inspect the group ID and revision before retrying."
OPERATIONS = (
    inspect(read_grants, "Read stored grants, not effective access. Use the returned instance_id for patch_group_grant, "
            "even when no grants match. A missing group returns group_not_found."),
    change(patch_grant, "Use group_id and instance_id from read_group_grants. Register new groups explicitly with create_group. "
           "Use grant or revoke only for skills. Use patch_connectors even for one connector or capability; "
           "disabled removes a direct grant, not inherited access. Grant only individual capabilities on sdk:<UUID>. "
           "set_namespace_access uses the policy revision from list_namespaces. For set_internal_exposure use "
           "provider_key internal:<provider> and expected_revision from read_internal_tool_exposure.",
           interaction=Interaction.REVERSIBLE,
           recovery="The patch may have applied. Check read_group_grants and any affected policies, including "
                    "read_internal_tool_exposure for internal overrides, before retrying."),
    change(create, "Creating a group grants no permissions and changes no provider mappings.",
           interaction=Interaction.REVERSIBLE, recovery=_GROUP_RECOVERY),
    change(update, "Use the exact ID and current revision from list_groups for metadata updates.",
           interaction=Interaction.REVERSIBLE, recovery=_GROUP_RECOVERY),
)
