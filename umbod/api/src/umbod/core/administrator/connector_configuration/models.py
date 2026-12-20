from typing import Annotated, Literal, Optional, Union

from pydantic import ConfigDict, Field

from umbod.core.capabilities.descriptions import CapabilityDescription
from umbod.core.tool_exposure import ExposureState, ProviderExposure
from umbod.proxies import Model


class _StrictModel(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AdministratorPrincipal(_StrictModel):
    memberships: tuple[str, ...]


class ConnectorReference(_StrictModel):
    connector_kind: Literal["native", "downstream_mcp"]
    connector_id: str = Field(min_length=1)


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
