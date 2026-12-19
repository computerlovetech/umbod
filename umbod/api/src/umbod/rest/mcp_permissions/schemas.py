from typing import Literal

from umbod.core.tool_exposure import ExposureState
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
