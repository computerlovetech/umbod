from typing import Protocol

from .history import Revision
from .runner import MigrationStatus


class DatabaseMigrations(Protocol):
    async def status(self) -> MigrationStatus: ...

    async def apply(self) -> tuple[Revision, ...]: ...
