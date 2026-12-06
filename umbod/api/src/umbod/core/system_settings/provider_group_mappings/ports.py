from typing import Protocol

from ..ports import SettingsNotConfigured
from .models import MappingsSaved, ProviderGroupMappings, UnregisteredMappingGroups


class ProviderGroupMappingsStore(Protocol):
    async def read(self) -> ProviderGroupMappings | SettingsNotConfigured: ...

    async def replace(self, mappings: ProviderGroupMappings) -> MappingsSaved | UnregisteredMappingGroups: ...

    async def reset(self) -> None: ...
