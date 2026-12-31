from typing import Annotated, Literal, Optional, Union

from pydantic import ConfigDict, Field, model_validator

from umbod.core.groups.models import GroupInstanceId
from umbod.core.identity.sdk import NonSdkConnectorId
from umbod.core.capabilities.descriptions import CapabilityDescription
from umbod.core.tool_exposure import ExposureState
from umbod.proxies import Model

from ..grants.patches import ConnectorGrantBatch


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
    expected_revision: int = Field(ge=0, strict=True)


class SetCapabilityDescription(_StrictModel):
    operation: Literal["set_capability_description"]
    description: CapabilityDescription
    expected_revision: int = Field(ge=0, strict=True)


class UseSystemCapabilityDescription(_StrictModel):
    operation: Literal["use_system_capability_description"]
    expected_revision: int = Field(ge=0, strict=True)


class PatchGroupGrant(_StrictModel):
    operation: Literal["patch_group_grant"]
    group_id: str = Field(pattern=r"\S", description="Exact registered group ID without trimming.")
    instance_id: GroupInstanceId = Field(description="Current registration identity from read_group_grants.")
    patch: ConnectorGrantBatch

    @model_validator(mode="after")
    def exact_targets(self) -> "PatchGroupGrant":
        for item in (*self.patch.connectors, *self.patch.capabilities, *self.patch.exposures):
            if "*" in item.connector_id or not item.connector_id.strip():
                raise ValueError("Expected an exact connector ID")
        if any("*" in item.capability_key or not item.capability_key.strip() for item in self.patch.capabilities):
            raise ValueError("Expected an exact capability key")
        return self


CapabilityOperation = Annotated[
    SetCapabilityActivation | SetCapabilityInvocationPolicy | SetCapabilityDescription | UseSystemCapabilityDescription,
    Field(discriminator="operation"),
]


def has_duplicate_targets(operations: tuple[CapabilityOperation, ...]) -> bool:
    targets = {
        (op.operation, op.capability_kind, op.capability_key)
        if isinstance(op, (SetCapabilityActivation, SetCapabilityInvocationPolicy))
        else ("description",)
        for op in operations
    }
    return len(targets) != len(operations)


class CapabilityPatch(_StrictModel):
    operations: tuple[CapabilityOperation, ...] = Field(min_length=1)


ConnectorConfigurationOperation = Annotated[
    CapabilityOperation | PatchGroupGrant, Field(discriminator="operation"),
]


class ConnectorDesiredState(_StrictModel):
    operations: tuple[ConnectorConfigurationOperation, ...] = Field(
        default=(), description="Partial changes. Empty operations read configuration without changes.",
        json_schema_extra={
            "uniqueItems": True,
            "contains": {"properties": {"operation": {"enum": ["set_capability_description", "use_system_capability_description"]}}},
            "minContains": 0, "maxContains": 1,
        },
    )

    @property
    def controls(self) -> tuple[CapabilityOperation, ...]:
        return tuple(op for op in self.operations if not isinstance(op, PatchGroupGrant))

    @property
    def groups(self) -> tuple[PatchGroupGrant, ...]:
        return tuple(op for op in self.operations if isinstance(op, PatchGroupGrant))

    @model_validator(mode="after")
    def unique_targets(self) -> "ConnectorDesiredState":
        groups = self.groups
        if has_duplicate_targets(self.controls) or len({op.group_id for op in groups}) != len(groups):
            raise ValueError("Do not repeat a configuration target")
        if len({item.expected_revision for op in groups for item in op.patch.exposures}) > 1:
            raise ValueError("Use the same exposure revision for all groups")
        return self

    def matches(self, connector_id: str, *, sdk: bool) -> bool:
        for op in self.groups:
            patch = op.patch
            if sdk and patch.connectors:
                return False
            if any(item.connector_id != connector_id for item in (*patch.connectors, *patch.capabilities, *patch.exposures)):
                return False
        return True

    def is_empty(self) -> bool:
        return not self.operations
