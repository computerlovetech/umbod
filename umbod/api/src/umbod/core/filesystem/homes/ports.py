from dataclasses import dataclass
from typing import Protocol

from ..authorization import FilesystemIdentityResolver
from ..authorization.managed import FilesystemCaller
from ..models import Node
from ..transactions import FilesystemSession
from .models import HomeBinding


class HomeStore(Protocol):
    async def save(self, binding: HomeBinding) -> None: ...


@dataclass(frozen=True)
class HomeTransaction(FilesystemSession):
    homes: HomeStore


class HomeTransactions(Protocol):
    async def get_or_provision(self, caller: FilesystemCaller, resolver: FilesystemIdentityResolver) -> Node: ...
