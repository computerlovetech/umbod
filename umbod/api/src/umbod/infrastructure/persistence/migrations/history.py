from typing import Protocol

from pydantic import ConfigDict, Field

from umbod.proxies import Model


class Revision(Model):
    model_config = ConfigDict(frozen=True, strict=True)

    version: int = Field(gt=0)
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")


class MigrationHistory(Protocol):
    async def load(self) -> tuple[Revision, ...]: ...

    async def record(self, revision: Revision) -> None: ...
