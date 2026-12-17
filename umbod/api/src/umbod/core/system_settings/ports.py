from enum import Enum
from typing import Protocol

from umbod.core.tool_exposure import ExposureState

from .models import SystemSettings, UpdateMcpFilesystemSettings, UpdatePortableConnectorSettings, UpdateSystemSettings


class SettingsNotConfigured(Enum):
    UNSET = "unset"


class ExposureReader(Protocol):
    async def get(self, key: str) -> ExposureState: ...


class SystemSettingsReader(Protocol):
    async def read(self) -> SystemSettings | SettingsNotConfigured: ...


class SystemSettingsWriter(Protocol):
    async def update(
        self, command: UpdateSystemSettings | UpdatePortableConnectorSettings | UpdateMcpFilesystemSettings
    ) -> SystemSettings: ...

    async def reset_mcp_file_deletion_approval(self) -> None: ...
