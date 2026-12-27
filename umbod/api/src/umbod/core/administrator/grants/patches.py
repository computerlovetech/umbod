from typing import Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator

from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    ConnectorPermissionUpdate,
    GroupExposureUpdate,
    PermissionStatus,
)
from umbod.core.skills.grants import SkillAction, SkillRef
from umbod.core.tool_exposure import ExposureMode

from ..models import AdministratorModel


class SkillTarget(SkillRef):
    kind: Literal["skill"]


class SkillGrantPatch(AdministratorModel):
    operation: Literal["grant", "revoke"]
    resource: SkillTarget
    action: SkillAction


class NamespaceTarget(AdministratorModel):
    kind: Literal["filesystem_namespace"]
    namespace_id: UUID


class NamespaceGrantPatch(AdministratorModel):
    operation: Literal["set_namespace_access"]
    resource: NamespaceTarget
    access: Literal["read", "read_write", "none"] = Field(
        description="Replace only this group's access bundle. Use none to remove it."
    )
    expected_revision: int = Field(strict=True, ge=1, description="Current shared namespace policy revision.")


class ConnectorKey(AdministratorModel):
    connector_id: str = Field(min_length=1, description="Exact connector ID, including portable: prefix when applicable.")


class CapabilityKey(ConnectorKey):
    capability_kind: CapabilityKind
    capability_key: str = Field(min_length=1)

    def reference(self) -> ConnectorCapabilityRef:
        return ConnectorCapabilityRef(self.connector_id, self.capability_kind, self.capability_key)


class ConnectorTarget(ConnectorKey):
    kind: Literal["connector"]


class CapabilityTarget(CapabilityKey):
    kind: Literal["connector_capability"]


class ExactPermissionPatch(AdministratorModel):
    operation: Literal["grant", "revoke"]

    @property
    def status(self) -> PermissionStatus:
        return "enabled" if self.operation == "grant" else "disabled"


class ConnectorGrantPatch(ExactPermissionPatch):
    resource: ConnectorTarget
    action: Literal["access"]

    def permissions(self) -> ConnectorPermissionPatch:
        return ConnectorPermissionPatch(
            connectors=(ConnectorPermissionUpdate(self.resource.connector_id, self.status),), capabilities=(),
        )


class CapabilityGrantPatch(ExactPermissionPatch):
    resource: CapabilityTarget
    action: Literal["use"]

    def permissions(self) -> ConnectorPermissionPatch:
        return ConnectorPermissionPatch(
            connectors=(), capabilities=(CapabilityPermissionUpdate(self.resource.reference(), self.status),),
        )


class ConnectorChange(ConnectorKey):
    permission_status: PermissionStatus


class CapabilityChange(CapabilityKey):
    permission_status: PermissionStatus


class ExposureChange(ConnectorKey):
    expected_revision: int = Field(strict=True, ge=0, description="Current connector exposure revision.")
    mode: ExposureMode | Literal["inherit"] = Field(description="Use inherit to remove this group's override.")


class ConnectorGrantBatch(AdministratorModel):
    model_config = ConfigDict(json_schema_extra={
        "not": {"properties": {name: {"maxItems": 0} for name in ("connectors", "capabilities", "exposures")}}
    })

    operation: Literal["patch_connectors"] = Field(
        description="Apply at least one grant or exposure change atomically. Do not repeat targets within a list."
    )
    connectors: tuple[ConnectorChange, ...] = ()
    capabilities: tuple[CapabilityChange, ...] = ()
    exposures: tuple[ExposureChange, ...] = ()

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not (self.connectors or self.capabilities or self.exposures):
            raise ValueError("At least one permission or exposure change is required")
        if (
            len({item.connector_id for item in self.connectors}) != len(self.connectors)
            or len({item.reference() for item in self.capabilities}) != len(self.capabilities)
            or len({item.connector_id for item in self.exposures}) != len(self.exposures)
        ):
            raise ValueError("Duplicate permission or exposure target")
        return self

    def permissions(self) -> ConnectorPermissionPatch:
        return ConnectorPermissionPatch(
            connectors=tuple(ConnectorPermissionUpdate(item.connector_id, item.permission_status) for item in self.connectors),
            capabilities=tuple(CapabilityPermissionUpdate(item.reference(), item.permission_status) for item in self.capabilities),
            exposures=tuple(GroupExposureUpdate(item.connector_id, item.expected_revision, item.mode) for item in self.exposures),
        )


type GroupGrantPatchRequest = SkillGrantPatch | ConnectorGrantPatch | CapabilityGrantPatch | ConnectorGrantBatch | NamespaceGrantPatch
