from typing import Literal, Self

from pydantic import ConfigDict, Field, model_validator
from umbod.core.tool_exposure import ExposureMode, ExposureState
from umbod.rest.proxies import Model


class AssignableConnectorPermissionTargetResponse(Model):
    connector_id: str
    display_name: str
    icon_url: str


class ConnectorExposureTargetResponse(AssignableConnectorPermissionTargetResponse):
    exposure: ExposureState
    direct_only: bool


class AssignableCapabilityPermissionTargetResponse(Model):
    connector_id: str
    capability_kind: Literal["tool", "prompt", "resource", "resource_template"]
    capability_key: str
    display_name: str


class DescribedCapabilityTargetResponse(AssignableCapabilityPermissionTargetResponse):
    description: str


class AssignablePermissionTargetsResponse(Model):
    connectors: list[ConnectorExposureTargetResponse | AssignableConnectorPermissionTargetResponse]
    capabilities: list[DescribedCapabilityTargetResponse | AssignableCapabilityPermissionTargetResponse]


class ConnectorPermissionUpdateRequest(Model):
    model_config = ConfigDict(extra="forbid")

    connector_id: str = Field(min_length=1)
    permission_status: Literal["enabled", "disabled"]


class CapabilityPermissionUpdateRequest(Model):
    model_config = ConfigDict(extra="forbid")

    connector_id: str = Field(min_length=1)
    capability_kind: Literal["tool", "prompt", "resource", "resource_template"]
    capability_key: str = Field(min_length=1)
    permission_status: Literal["enabled", "disabled"]


class GroupExposureUpdateRequest(Model):
    model_config = ConfigDict(extra="forbid")

    connector_id: str = Field(min_length=1)
    expected_revision: int = Field(strict=True, ge=0)
    mode: ExposureMode | Literal["inherit"]


class UpdateGroupPermissionsApiRequest(Model):
    model_config = ConfigDict(extra="forbid")

    connectors: list[ConnectorPermissionUpdateRequest] = Field(default_factory=list)
    capabilities: list[CapabilityPermissionUpdateRequest] = Field(default_factory=list)
    exposures: list[GroupExposureUpdateRequest] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not self.connectors and not self.capabilities and not self.exposures:
            raise ValueError("At least one permission change is required")
        connector_ids = [connector.connector_id for connector in self.connectors]
        if len(connector_ids) != len(set(connector_ids)):
            raise ValueError("Duplicate connector permission target")
        capability_ids = [
            (item.connector_id, item.capability_kind, item.capability_key)
            for item in self.capabilities
        ]
        if len(capability_ids) != len(set(capability_ids)):
            raise ValueError("Duplicate capability permission target")
        if len({item.connector_id for item in self.exposures}) != len(self.exposures):
            raise ValueError("Duplicate connector exposure target")
        return self
