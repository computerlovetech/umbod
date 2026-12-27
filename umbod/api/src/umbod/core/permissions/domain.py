from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.tool_exposure import Exposure, ExposureMode, ProviderExposure
from umbod.proxies import Model
from umbod.core.capabilities.domain import CapabilityKind, ReadOnlyHint


PermissionChangeStatus = Literal["applied", "rejected"]
PermissionStatus = Literal["enabled", "disabled"]


@dataclass(frozen=True)
class ConnectorCapabilityRef:
    connector_id: str
    capability_kind: CapabilityKind
    capability_key: str


@dataclass(frozen=True)
class ConnectorToolRef:
    connector_id: str
    operation_name: str

    def as_capability(self) -> ConnectorCapabilityRef:
        return ConnectorCapabilityRef(
            connector_id=self.connector_id,
            capability_kind="tool",
            capability_key=self.operation_name,
        )

    @classmethod
    def from_capability(cls, capability: ConnectorCapabilityRef) -> "ConnectorToolRef":
        if capability.capability_kind != "tool":
            raise ValueError("ConnectorToolRef requires capability_kind='tool'")
        return cls(connector_id=capability.connector_id, operation_name=capability.capability_key)


@dataclass(frozen=True)
class AssignableConnectorPermissionTarget:
    connector_id: str
    display_name: str


@dataclass(frozen=True)
class DirectOnlyConnectorTarget(AssignableConnectorPermissionTarget):
    pass


@dataclass(frozen=True)
class AssignableCapabilityPermissionTarget:
    connector_id: str
    capability_kind: CapabilityKind
    capability_key: str
    display_name: str
    description: str = ""
    read_only_hint: ReadOnlyHint = "unknown"


@dataclass(frozen=True)
class AssignablePermissionTargets:
    connectors: tuple[AssignableConnectorPermissionTarget, ...]
    capabilities: tuple[AssignableCapabilityPermissionTarget, ...]

    @property
    def tools(self) -> tuple[AssignableCapabilityPermissionTarget, ...]:
        return tuple(
            capability
            for capability in self.capabilities
            if capability.capability_kind == "tool"
        )


class GroupPermissionSummary(Model):
    group_id: str


@dataclass(frozen=True)
class GroupPermissionSet:
    group_id: str
    connector_ids: tuple[str, ...]
    capabilities: tuple[ConnectorCapabilityRef, ...]

    @property
    def tools(self) -> tuple[ConnectorToolRef, ...]:
        return tuple(
            ConnectorToolRef.from_capability(capability)
            for capability in self.capabilities
            if capability.capability_kind == "tool"
        )


@dataclass(frozen=True)
class ConnectorPermissionUpdate:
    connector_id: str
    permission_status: PermissionStatus


def supports_connector_grant(connector_id: str) -> bool:
    try:
        managed_id_from_permission_id(connector_id)
    except ValueError:
        return True
    return False


def contains_managed_connector_grant(updates: Iterable[ConnectorPermissionUpdate]) -> bool:
    return any(
        item.permission_status == "enabled" and not supports_connector_grant(item.connector_id)
        for item in updates
    )


@dataclass(frozen=True)
class CapabilityPermissionUpdate:
    capability: ConnectorCapabilityRef
    permission_status: PermissionStatus


@dataclass(frozen=True, slots=True)
class GroupExposureUpdate:
    connector_id: str
    expected_revision: int
    mode: ExposureMode | Literal["inherit"]

    @property
    def provider_key(self) -> str:
        return f"connector:{self.connector_id}"

    def apply(self, group_id: str, policy: ProviderExposure) -> ProviderExposure:
        groups = policy.groups.copy()
        if self.mode == "inherit":
            groups.pop(group_id, None)
        else:
            groups[group_id] = Exposure(mode=self.mode)
        return ProviderExposure(mode=policy.mode, groups=groups)


@dataclass(frozen=True, slots=True)
class ConnectorPermissionPatch:
    connectors: tuple[ConnectorPermissionUpdate, ...]
    capabilities: tuple[CapabilityPermissionUpdate, ...]
    exposures: tuple[GroupExposureUpdate, ...] = ()


@dataclass(frozen=True, slots=True)
class GrantTargetSnapshot:
    connector_ids: frozenset[str]
    downstream_revisions: dict[str, int]
    managed_revisions: dict[str, str]


class ConnectorPermissionPatchFailure(StrEnum):
    UNSUPPORTED_RESOURCE_KIND = "unsupported_resource_kind"
    INVALID_PROVIDER_KEY = "invalid_provider_key"
    DIRECT_TOOLS_REQUIRED = "direct_tools_required"
    EXPOSURE_REVISION_CONFLICT = "tool_exposure_revision_conflict"
    UNKNOWN_GROUP = "unknown_group"
    DUPLICATE_TARGET = "duplicate_target"
    GROUP_INSTANCE_CHANGED = "group_instance_changed"
    CONNECTOR_NOT_FOUND = "connector_not_found"
    CONNECTOR_CAPABILITY_NOT_FOUND = "connector_capability_not_found"
    STORAGE_UNAVAILABLE = "storage_unavailable"


type ConnectorPermissionPatchResult = Literal["applied"] | ConnectorPermissionPatchFailure


@dataclass(frozen=True)
class ToolPermissionUpdate:
    tool: ConnectorToolRef
    permission_status: PermissionStatus

    def as_capability_update(self) -> CapabilityPermissionUpdate:
        return CapabilityPermissionUpdate(
            capability=self.tool.as_capability(),
            permission_status=self.permission_status,
        )


@dataclass(frozen=True)
class UpdateGroupPermissionsRequest:
    group_id: str
    connectors: tuple[ConnectorPermissionUpdate, ...]
    capabilities: tuple[CapabilityPermissionUpdate, ...]


@dataclass(frozen=True)
class PermissionChangeResult:
    status: PermissionChangeStatus
    group_id: str
    message: str | None = None
    clients_notified: bool = False


def _capability_sort_key(capability: ConnectorCapabilityRef) -> tuple[str, str, str]:
    return (capability.connector_id, capability.capability_kind, capability.capability_key)
