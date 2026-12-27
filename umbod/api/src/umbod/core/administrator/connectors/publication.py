from dataclasses import dataclass
from typing import Protocol

from umbod.core.publishing import PublishState


class Publisher[Identifier](Protocol):
    async def publish(self, connector_id: Identifier) -> None: ...

    async def unpublish(self, connector_id: Identifier) -> None: ...


@dataclass(frozen=True)
class ConnectorPublication[Identifier]:
    publisher: Publisher[Identifier]
    connector_id: Identifier

    async def apply(self, state: PublishState) -> None:
        if state == "published":
            await self.publisher.publish(self.connector_id)
        else:
            await self.publisher.unpublish(self.connector_id)
