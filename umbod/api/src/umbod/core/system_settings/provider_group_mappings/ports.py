from typing import Protocol

from ..ports import SettingsNotConfigured
from .models import ProviderGroupMappings, ProviderGroupMappingsUpdateResult, UpdateProviderGroupMappings


class ProviderGroupMappingsStore(Protocol):
    async def read(self) -> ProviderGroupMappings | SettingsNotConfigured: ...

    async def update(self, command: UpdateProviderGroupMappings) -> ProviderGroupMappingsUpdateResult: ...
