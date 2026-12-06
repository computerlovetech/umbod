from typing import Protocol

from .models import RegistryPage, RegistrySearch, RegistryUnavailable


class McpRegistry(Protocol):
    async def search(self, query: RegistrySearch) -> RegistryPage | RegistryUnavailable: ...
