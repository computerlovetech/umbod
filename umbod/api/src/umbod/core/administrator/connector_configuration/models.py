from typing import Annotated, Literal, Optional, Union

from pydantic import ConfigDict, Field, model_validator

from umbod.core.groups.models import GroupInstanceId
from umbod.core.identity.sdk import NonSdkConnectorId
from umbod.core.capabilities.descriptions import CapabilityDescription
from umbod.core.tool_exposure import ExposureState, ProviderExposure
from umbod.proxies import Model


class _StrictModel(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AdministratorPrincipal(_StrictModel):
    memberships: tuple[str, ...]


class ConnectorReference(_StrictModel):
    connector_kind: Literal["downstream_mcp"]
    connector_id: NonSdkConnectorId = Field(min_length=1)


class InvocationPolicyState(_StrictModel):
    mode: Literal["direct", "ask"]
    revision: int = Field(ge=0)


class CapabilityState(_StrictModel):
    capability_kind: Literal["tool", "prompt", "resource", "resource_template"]
    capability_key: str
    activation_status: Literal["enabled", "disabled"]
    invocation_policy: Optional[InvocationPolicyState] = None


class SystemDescriptionState(_StrictModel):
    state: Literal["system"]
    revision: int = Field(ge=0)


class OverriddenDescriptionState(_StrictModel):
    state: Literal["overridden"]
    description: str
    revision: int = Field(ge=0)


CapabilityDescriptionState = Annotated[
    Union[SystemDescriptionState, OverriddenDescriptionState],
    Field(discriminator="state"),
]


class CapabilityPermissionState(_StrictModel):
    capability_kind: Literal["tool", "prompt", "resource", "resource_template"]
    capability_key: str
    status: Literal["enabled", "disabled"]


class ManagedGroupPermissions(_StrictModel):
    group_id: str = Field(pattern=r"\S", description="Exact registered group ID without trimming.")
    instance_id: GroupInstanceId = Field(description="Current registration identity from read_group_grants.")
    capabilities: tuple[CapabilityPermissionState, ...]


class GroupPermissionState(_StrictModel):
    group_id: str
    connector_status: Literal["enabled", "disabled"]
    capabilities: tuple[CapabilityPermissionState, ...]


class ConnectorConfigurableState(_StrictModel):
    connector: ConnectorReference
    capabilities: tuple[CapabilityState, ...] = ()
    capability_description: CapabilityDescriptionState
    exposure: ExposureState
    group_permissions: tuple[GroupPermissionState, ...] = ()


class CapabilityPermissionDesiredState(_StrictModel):
    capability_kind: Literal["tool", "prompt", "resource", "resource_template"]
    capability_key: str = Field(min_length=1)
    status: Literal["enabled", "disabled"]


class SetCapabilityActivation(_StrictModel):
    operation: Literal["set_capability_activation"]
    capability_kind: Literal["tool", "prompt", "resource", "resource_template"]
    capability_key: str = Field(min_length=1)
    activation_status: Literal["enabled", "disabled"]


class SetCapabilityInvocationPolicy(_StrictModel):
    operation: Literal["set_capability_invocation_policy"]
    capability_kind: Literal["tool"]
    capability_key: str = Field(min_length=1)
    mode: Literal["direct", "ask"]
    expected_revision: int = Field(ge=0)


class SetCapabilityDescription(_StrictModel):
    operation: Literal["set_capability_description"]
    description: CapabilityDescription
    expected_revision: int = Field(ge=0)


class UseSystemCapabilityDescription(_StrictModel):
    operation: Literal["use_system_capability_description"]
    expected_revision: int = Field(ge=0)


class UpdateGroupPermissions(_StrictModel):
    operation: Literal["update_group_permissions"]
    group_id: str = Field(min_length=1)
    connector_status: Optional[Literal["enabled", "disabled"]] = None
    capabilities: tuple[CapabilityPermissionDesiredState, ...] = ()


CapabilityOperation = Annotated[
    SetCapabilityActivation | SetCapabilityInvocationPolicy | SetCapabilityDescription | UseSystemCapabilityDescription,
    Field(discriminator="operation"),
]


class SetToolExposure(_StrictModel):
    operation: Literal["set_tool_exposure"]
    expected_revision: int = Field(ge=0, strict=True)
    policy: ProviderExposure = Field(
        description="Keep the deployment mode returned by inspection and replace all group overrides. "
        "Group keys must be registered IDs. UploadedFile tools require Direct mode everywhere."
    )


PatchOperation = Annotated[CapabilityOperation | SetToolExposure, Field(discriminator="operation")]


def has_duplicate_targets(operations: tuple[PatchOperation, ...]) -> bool:
    targets = {
        (op.operation, op.capability_kind, op.capability_key)
        if isinstance(op, (SetCapabilityActivation, SetCapabilityInvocationPolicy))
        else ("exposure",) if isinstance(op, SetToolExposure) else ("description",)
        for op in operations
    }
    return len(targets) != len(operations)


class CapabilityPatch(_StrictModel):
    operations: tuple[PatchOperation, ...] = Field(min_length=1)


class ManagedCapabilityPermission(CapabilityPermissionDesiredState):
    capability_key: str = Field(min_length=1, pattern=r"^[^*]+$", description="Exact active capability key, never a wildcard.")


class UpdateManagedGroupPermissions(_StrictModel):
    operation: Literal["update_group_permissions"]
    group_id: str = Field(pattern=r"\S", description="Exact registered group ID without trimming.")
    instance_id: GroupInstanceId = Field(description="Current registration identity from read_group_grants.")
    capabilities: tuple[ManagedCapabilityPermission, ...] = Field(min_length=1, json_schema_extra={"uniqueItems": True})

    @model_validator(mode="after")
    def unique_capabilities(self) -> "UpdateManagedGroupPermissions":
        if len({(op.capability_kind, op.capability_key) for op in self.capabilities}) != len(self.capabilities):
            raise ValueError("Do not repeat a capability within a group")
        return self


ManagedOperation = Annotated[PatchOperation | UpdateManagedGroupPermissions, Field(discriminator="operation")]


class ManagedDesiredState(_StrictModel):
    operations: tuple[ManagedOperation, ...] = Field(
        default=(), description="Partial SDK changes. Empty operations read configuration without changes.",
    )

    @property
    def controls(self) -> tuple[PatchOperation, ...]:
        return tuple(op for op in self.operations if not isinstance(op, UpdateManagedGroupPermissions))

    @property
    def groups(self) -> tuple[UpdateManagedGroupPermissions, ...]:
        return tuple(op for op in self.operations if isinstance(op, UpdateManagedGroupPermissions))

    @model_validator(mode="after")
    def unique_targets(self) -> "ManagedDesiredState":
        if has_duplicate_targets(self.controls) or len({op.group_id for op in self.groups}) != len(self.groups):
            raise ValueError("Do not repeat an SDK configuration target")
        return self


ConnectorConfigurationOperation = Annotated[
    PatchOperation | UpdateGroupPermissions, Field(discriminator="operation"),
]


class ConnectorDesiredState(_StrictModel):
    operations: tuple[ConnectorConfigurationOperation, ...] = Field(
        default=(),
        description="Partial desired state operations; omitted or empty operations read the current configuration without changes.",
    )

    def is_empty(self) -> bool:
        return not self.operations
