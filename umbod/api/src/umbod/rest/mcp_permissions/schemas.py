from typing import Literal

from pydantic import ConfigDict, Field

from umbod.core.tool_exposure import ExposureMode
from umbod.rest.proxies import Model


class _InventoryResponse(Model):
    model_config = ConfigDict(extra="forbid", strict=True)


class AssignableExposureResponse(_InventoryResponse):
    revision: int = Field(ge=0)
    default_mode: ExposureMode


class AssignableConnectorPermissionTargetResponse(_InventoryResponse):
    connector_id: str
    display_name: str
    icon_url: str
    exposure: AssignableExposureResponse
    direct_only: bool


class AssignableCapabilityPermissionTargetResponse(_InventoryResponse):
    connector_id: str
    capability_kind: Literal["tool", "prompt", "resource", "resource_template"]
    capability_key: str
    display_name: str
    description: str


class AssignablePermissionTargetsResponse(_InventoryResponse):
    connectors: list[AssignableConnectorPermissionTargetResponse]
    capabilities: list[AssignableCapabilityPermissionTargetResponse]
