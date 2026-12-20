from ..service import require_administrator
from .changes import check_revision, snapshot
from .models import (
    EffectiveProviderGroupMappings,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsUpdateResult,
    ResetProviderGroupMappings,
    UpdateProviderGroupMappings,
)
from .ports import ProviderGroupMappingsStore


class ProviderGroupMappingsService:
    def __init__(self, store: ProviderGroupMappingsStore) -> None:
        self._store = store

    async def get(self, actor_role: str) -> EffectiveProviderGroupMappings:
        require_administrator(actor_role)
        return snapshot(await self._store.read())

    async def prepare_reset(
        self, actor_role: str, command: ResetProviderGroupMappings
    ) -> EffectiveProviderGroupMappings | ProviderGroupMappingsRevisionConflict:
        return check_revision(await self.get(actor_role), command.expected_revision)

    async def update(
        self, actor_role: str, command: UpdateProviderGroupMappings
    ) -> ProviderGroupMappingsUpdateResult:
        require_administrator(actor_role)
        return await self._store.update(command)
