from enum import StrEnum
from typing import Final

from pydantic import ConfigDict, Field, StrictBool

from umbod.core.tool_exposure import ExposureState, ProviderKey
from umbod.proxies import Model

DEFAULT_REQUIRE_MCP_FILE_DELETION_APPROVAL: Final[bool] = True


class FilesystemSettings(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    require_mcp_file_deletion_approval: StrictBool = (
        DEFAULT_REQUIRE_MCP_FILE_DELETION_APPROVAL
    )


class SystemSettings(FilesystemSettings):
    portable_connectors_enabled: StrictBool = False
    mcp_filesystem_enabled: StrictBool = True
    provider_exposure: dict[ProviderKey, ExposureState] = Field(default_factory=dict)


class SettingsSource(StrEnum):
    ADMIN_OVERRIDE = "admin_override"
    DEPLOYMENT_DEFAULT = "deployment_default"
    BUILT_IN_DEFAULT = "built_in_default"


class SettingsNamespace(StrEnum):
    FILESYSTEM = "filesystem"
    FILESYSTEM_MCP = "filesystem-mcp"
    PORTABLE_CONNECTORS = "portable-connectors"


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


class UpdatePortableConnectorSettings(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    portable_connectors_enabled: StrictBool
