from typing import Annotated, Literal

from mcp.types import InputRequiredResult
from pydantic import ConfigDict, Field, WithJsonSchema, field_validator
from pydantic.json_schema import SkipJsonSchema

from umbod.core.administrator import PatchGroupPermissions
from umbod.core.administrator.grant_assignments import GrantSelection, GroupGrantAssignments
from umbod.core.groups.models import (
    Group, GroupDescription, GroupInstance, GroupInstanceId, GroupLabel, GroupRevision, RegisterGroupMetadata, UpdateGroupMetadata,
)
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorPermissionUpdate, GroupPermissionSet
from umbod.core.responses import RetryAdvice
from umbod.core.administrator.grant_patches import GroupGrantPatchRequest
from umbod.mcp.administrator.grants import RegisteredGroupGrants
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change, inspect
from umbod.mcp.tools.errors import operation_rejected
from umbod.proxies import Model
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.mcp.administrator.services import AdministratorServices


def _legacy_grant_selection() -> Literal["legacy"]:
    return "legacy"


class ReadGroupGrants(OperationInput):
    operation: Literal["read_group_grants"] = Field(
        description="Read stored assignments and the registration identity needed for patch_group_grant."
    )
    group_id: str = Field(strict=True, description="Exact group ID from list_groups, without trimming.")
    resource_kind: GrantSelection = Field(default="all", description="Filter stored grants by kind, or read all kinds.")


class PatchGroupGrant(OperationInput):
    operation: Literal["patch_group_grant"] = Field(description="Apply one reversible patch to an existing registration.")
    group_id: str = Field(strict=True, pattern=r"\S", description="Exact group ID from read_group_grants, without trimming.")
    instance_id: GroupInstanceId = Field(description="Registration identity from read_group_grants, not the metadata revision.")
    patch: GroupGrantPatchRequest = Field(description="Grant or revoke one exact assignment, patch connectors, or set namespace access.")


class ReadGroupPermissions(OperationInput):
    operation: Literal["read_group_permissions"] = Field(
        description="Read stored assignments for one group, not effective access."
    )
    group_id: str = Field(
        strict=True,
        description="Exact group ID, without trimming; an empty string can identify a legacy group.",
    )
    resource_kind: GrantSelection | SkipJsonSchema[Literal["legacy"]] = Field(
        default_factory=_legacy_grant_selection,
        description="Return typed assignments for this kind, or all supported kinds with 'all'. "
        "Omit to keep the connector and capability response.",
    )

    @field_validator("resource_kind", mode="before")
    @classmethod
    def reject_explicit_legacy(cls, value: object) -> object:
        if value == "legacy":
            raise ValueError("Omit resource_kind to read legacy connector permissions")
        return value


class UpdateGroupPermissions(PatchGroupPermissions):
    model_config = ConfigDict(
        json_schema_extra={
            "not": {
                "properties": {
                    "connectors": {"maxItems": 0},
                    "capabilities": {"maxItems": 0},
                },
            }
        }
    )

    operation: Literal["update_group_permissions"] = Field(
        description="Patch permissions for the exact, nonblank group ID. Supply at least one "
        "connector or capability change and do not repeat targets. Unlisted targets are unchanged. "
        "Enabled adds a direct grant; disabled removes it, not a deny. An accepted patch can register a missing group."
    )
    connectors: tuple[ConnectorPermissionUpdate, ...] = Field(
        default=(), description="Connector IDs and their requested permission statuses."
    )
    capabilities: tuple[CapabilityPermissionUpdate, ...] = Field(
        default=(),
        description="Capability references and their requested permission statuses.",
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


class DeleteGroup(OperationInput):
    operation: Literal["delete_group"] = Field(
        description="Delete one unused, unmapped group. Requires explicit human approval through MCP elicitation."
    )
    group_id: str = Field(description="Exact group ID from list_groups, without trimming.")
    expected_revision: GroupRevision = Field(description="Current revision from list_groups.")


class AppliedGroupPermissions(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    status: Literal["applied"] = "applied"


class DeletedGroup(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    deleted: Literal[True]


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


async def permissions(
    services: AdministratorServices, principal: AdministratorPrincipal, request: ReadGroupPermissions,
) -> GroupPermissionSet | GroupGrantAssignments:
    if request.resource_kind == "legacy":
        return await services.inspection.read_group_permissions(principal, request.group_id)
    return await services.inspection.read_group_grants(principal, request.group_id, request.resource_kind)


async def update_permissions(
    services: AdministratorServices, principal: AdministratorPrincipal, request: UpdateGroupPermissions,
) -> AppliedGroupPermissions:
    change_result = await services.changes.update_group_permissions(principal, request)
    if change_result.status == "rejected":
        raise operation_rejected(
            "group_permission_update_rejected",
            "The group permission patch was rejected. Check assignable targets and the exact grant keys.",
            RetryAdvice.AFTER_CORRECTION,
        )
    return AppliedGroupPermissions(group_id=change_result.group_id)


async def create(services: AdministratorServices, principal: AdministratorPrincipal, request: CreateGroup) -> Group:
    return await services.groups.create(
        principal, RegisterGroupMetadata(group_id=request.group_id, label=request.label, description=request.description),
    )


async def update(services: AdministratorServices, principal: AdministratorPrincipal, request: UpdateGroup) -> Group:
    return await services.groups.update(
        principal, request.group_id,
        UpdateGroupMetadata(label=request.label, description=request.description, expected_revision=request.expected_revision),
    )


async def delete(
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeleteGroup,
) -> DeletedGroup | InputRequiredResult:
    deletion = await services.groups.delete(principal, request.group_id, request.expected_revision)
    if isinstance(deletion, InputRequiredResult):
        return deletion
    return DeletedGroup(group_id=request.group_id, deleted=True)


_GROUP_RECOVERY = "Call admin_discover with request.operation list_groups and inspect the group ID and revision before retrying."
OPERATIONS = (
    inspect(read_grants, "Read stored grants, not effective access. Use the returned instance_id for patch_group_grant, "
            "even when no grants match. A missing group returns group_not_found."),
    change(patch_grant, "Use group_id and instance_id from read_group_grants. Grant or revoke skill use, connector access "
           "or capability use. patch_connectors applies grants and exposure overrides together. set_namespace_access "
           "replaces only this group's access using the policy revision from list_namespaces.",
           interaction=Interaction.REVERSIBLE,
           recovery="The patch may have applied. Check read_group_grants and any affected policies before retrying."),
    inspect(permissions, "Use an exact group ID. Omit resource_kind for connector and capability grants, or pass 'all' "
            "or a resource kind for typed assignments. These are stored grants, not effective access."),
    change(update_permissions, "Patch at least one connector or capability. Enabled adds a grant; disabled removes it (not a deny). "
           "Use portable:<UUID> IDs for portable grants. Grant connector access and individual tools independently.",
           interaction=Interaction.REVERSIBLE,
           recovery="The grants may already have changed. Call admin_inspect with request.operation read_group_permissions and the same group ID before retrying."),
    change(create, "Creating a group grants no permissions and changes no provider mappings.",
           interaction=Interaction.REVERSIBLE, recovery=_GROUP_RECOVERY),
    change(update, "Use the exact ID and current revision from list_groups for metadata updates.",
           interaction=Interaction.REVERSIBLE, recovery=_GROUP_RECOVERY),
    change(delete, "Use the exact ID and current revision from list_groups. Deletion always requires explicit human confirmation "
           "through MCP elicitation; if the client cannot prompt, use the admin UI.",
           interaction=Interaction.CONFIRM, recovery=_GROUP_RECOVERY),
)
