from enum import StrEnum
from operator import not_
from typing import Annotated, Final

from pydantic import AfterValidator, ConfigDict, Field, StrictBool, StringConstraints, field_validator

from umbod.core.group_grants.models import GrantName
from umbod.core.identity import UuidHex
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.tool_exposure import ExposureMode, ExposureState, ProviderKey
from umbod.proxies import Model

DEFAULT_REQUIRE_MCP_FILE_DELETION_APPROVAL: Final[bool] = True


class FilesystemSettings(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    require_mcp_file_deletion_approval: StrictBool = (
        DEFAULT_REQUIRE_MCP_FILE_DELETION_APPROVAL
    )


def _validate_connector_key(key: str) -> str:
    connector_id = key.removeprefix("connector:")
    if ":" in connector_id:
        managed_id_from_permission_id(connector_id)
    return key


ConnectorProviderKey = Annotated[
    str,
    StringConstraints(strict=True, pattern=r"^connector:[^\s*\p{Cc}]+$"),
    AfterValidator(_validate_connector_key),
]
type TargetExposureMap = dict[GrantName, dict[UuidHex, dict[ConnectorProviderKey, ExposureMode]]]


class SystemSettings(FilesystemSettings):
    sdk_connectors_enabled: StrictBool = False
    mcp_filesystem_enabled: StrictBool = True
    provider_exposure: dict[ProviderKey, ExposureState] = Field(default_factory=dict)
    target_exposure: TargetExposureMap = Field(default_factory=dict, exclude_if=not_)

    @field_validator("target_exposure")
    @classmethod
    def validate_targets(cls, values: TargetExposureMap) -> TargetExposureMap:
        if "group" in values:
            raise ValueError("Group policies belong to provider exposure")
        return {
            kind: {key: choices for key, choices in targets.items() if choices}
            for kind, targets in values.items()
            if any(targets.values())
        }


class SettingsSource(StrEnum):
    ADMIN_OVERRIDE = "admin_override"
    DEPLOYMENT_DEFAULT = "deployment_default"
    BUILT_IN_DEFAULT = "built_in_default"


class SettingsNamespace(StrEnum):
    FILESYSTEM = "filesystem"
    FILESYSTEM_MCP = "filesystem-mcp"
    SDK_CONNECTORS = "sdk-connectors"


class ResetSetting(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    key: str


class SetSetting(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    key: str
    value: StrictBool


class SettingSnapshot(Model):
    model_config = ConfigDict(frozen=True)

    key: str
    value: StrictBool
    source: SettingsSource
    available_actions: tuple[str, ...]


class NamespaceSnapshot(Model):
    model_config = ConfigDict(frozen=True)

    namespace: SettingsNamespace
    revision: str
    settings: tuple[SettingSnapshot, ...]


class EffectiveFilesystemSettings(Model):
    model_config = ConfigDict(frozen=True)

    settings: FilesystemSettings
    source: SettingsSource


class UpdateSystemSettings(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    require_mcp_file_deletion_approval: StrictBool


class UpdateMcpFilesystemSettings(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mcp_filesystem_enabled: StrictBool


class UpdateSdkConnectorSettings(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sdk_connectors_enabled: StrictBool
