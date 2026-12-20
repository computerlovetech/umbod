import logging

from .models import GroupPage, IdentityObservation, ObservedGroupSearch
from .ports import IdentityDirectoryStore

logger = logging.getLogger(__name__)


class ObservedGroupSearchService:
    def __init__(self, store: IdentityDirectoryStore, issuer: str, claim: str) -> None:
        self._store = store
        self._issuer = issuer
        self._claim = claim

    async def search(self, search: ObservedGroupSearch) -> GroupPage:
        return await self._store.search_groups(search.scoped(self._issuer, self._claim))


class IdentityObservationService:
    def __init__(self, store: IdentityDirectoryStore) -> None:
        self._store = store

    async def observe_best_effort(self, observation: IdentityObservation) -> None:
        try:
            await self._store.observe(observation)
        except Exception:
            logger.warning(
                "identity_directory_observation_failed",
                extra={"event": "identity_directory_observation_failed"},
            )
