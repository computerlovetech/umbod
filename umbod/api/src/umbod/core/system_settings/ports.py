from enum import Enum
from typing import Protocol

from umbod.core.tool_exposure import ExposureState

from .models import (
    NamespaceSnapshot,
    SystemSettings,
    UpdateMcpFilesystemSettings,
    UpdatePortableConnectorSettings,
    UpdateSystemSettings,
)
from .registry import NamespacePatch


class SettingsNotConfigured(Enum):
    UNSET = "unset"


class ExposureReader(Protocol):
    async def get(self, key: str) -> ExposureState: ...


class SystemSettingsReader(Protocol):
    async def read(self) -> SystemSettings | SettingsNotConfigured: ...


class SystemSettingsWriter(Protocol):
    async def patch(self, patch: NamespacePatch) -> NamespaceSnapshot: ...

    async def update(
        self, command: UpdateSystemSettings | UpdatePortableConnectorSettings | UpdateMcpFilesystemSettings
    ) -> SystemSettings: ...

    async def reset_mcp_file_deletion_approval(self) -> None: ...
