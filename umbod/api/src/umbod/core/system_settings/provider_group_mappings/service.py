from ..service import require_administrator
from .changes import snapshot
from .models import (
    EffectiveProviderGroupMappings,
    ProviderGroupMappingsChange,
    ProviderGroupMappingsUpdateResult,
)
from .ports import ProviderGroupMappingsStore


class ProviderGroupMappingsService:
    def __init__(self, store: ProviderGroupMappingsStore) -> None:
        self._store = store

    async def get(self, actor_role: str) -> EffectiveProviderGroupMappings:
        require_administrator(actor_role)
        return snapshot(await self._store.read())

    async def update(
        self, actor_role: str, command: ProviderGroupMappingsChange
    ) -> ProviderGroupMappingsUpdateResult:
        require_administrator(actor_role)
        return await self._store.update(command)
