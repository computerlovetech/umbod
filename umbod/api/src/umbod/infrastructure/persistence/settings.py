from typing import Literal
from urllib.parse import parse_qsl, unquote, urlsplit

from umbod.config import defaults
from umbod.config.base import ConfigModel


class ConnectorStoreConfig(ConfigModel):
    type: Literal["inmemory", "sqlite"] = "inmemory"
    sqlite_path: str = defaults.CONNECTOR_STORE_SQLITE_PATH

    @property
    def is_durable(self) -> bool:
        path = self.sqlite_path
        if self.type != "sqlite" or not path.strip() or path == ":memory:":
            return False
        if not path.startswith("file:"):
            return True
        uri = urlsplit(path)
        return unquote(uri.path) not in ("", ":memory:") and (
            "mode", "memory"
        ) not in parse_qsl(uri.query)


class InMemoryConnectorStoreConfig(ConnectorStoreConfig):
    type: Literal["inmemory"] = "inmemory"


class SQLiteConnectorStoreConfig(ConnectorStoreConfig):
    type: Literal["sqlite"] = "sqlite"
