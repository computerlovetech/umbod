from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import SecretStr

from tests.support.connector_plugins import SlackAdminConfiguration


@dataclass
class ConnectorToolMapping:
    connector_id: str
    operation_name: str
    description: str
    operation: Callable[..., dict[str, Any]]


def slack_configuration() -> SlackAdminConfiguration:
    return SlackAdminConfiguration(
        workspace_name="Computerlove",
        bot_token=SecretStr("xoxb-valid"),
        default_channel_id="C-PROJECT-ALPHA",
    )


@dataclass
class ConnectorPublishingRecord:
    connector_id: str
    published: bool


class InMemoryConnectorPublishingStore:
    def __init__(self) -> None:
        self._records: dict[str, ConnectorPublishingRecord] = {}

    async def publish_connector(self, connector_id: str) -> None:
        self._records[connector_id] = ConnectorPublishingRecord(
            connector_id=connector_id, published=True
        )

    async def is_published(self, connector_id: str) -> bool:
        record = self._records.get(connector_id)
        return record.published if record is not None else False
