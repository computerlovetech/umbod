from ..authorization import FilesystemIdentityResolver
from ..authorization.managed import FilesystemCaller
from ..browsing import NodeSummary, summary
from .ports import HomeTransactions


class HomeService:
    def __init__(self, resolver: FilesystemIdentityResolver, transactions: HomeTransactions) -> None:
        self._resolver = resolver
        self._transactions = transactions

    async def get_or_provision(self, caller: FilesystemCaller) -> NodeSummary:
        return summary(await self._transactions.get_or_provision(caller, self._resolver))
