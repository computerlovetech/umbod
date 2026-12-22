from typing import Protocol

from ..ports import SettingsNotConfigured
from .models import ProviderGroupMappings, ProviderGroupMappingsChange, ProviderGroupMappingsUpdateResult


class ProviderGroupMappingsStore(Protocol):
    async def read(self) -> ProviderGroupMappings | SettingsNotConfigured: ...

    async def update(self, command: ProviderGroupMappingsChange) -> ProviderGroupMappingsUpdateResult: ...
