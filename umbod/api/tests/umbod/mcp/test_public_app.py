from pathlib import Path

import pytest

from tests.mcp_fixtures import empty_connector_plugins
from umbod.config import AppConfig, InMemoryConnectorStoreConfig, PersistenceConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.mcp import public_app
from umbod.mcp.runtime_options import (
    HttpConnectorRuntimeStateSourceStrategy,
    StoreBackedConnectorRuntimeStateSourceStrategy,
)


@pytest.mark.parametrize(
    "storage,expected_strategy",
    [
        ({"type": "inmemory"}, HttpConnectorRuntimeStateSourceStrategy),
        ({"type": "sqlite", "sqlite_path": ":memory:"}, StoreBackedConnectorRuntimeStateSourceStrategy),
        ({"type": "sqlite", "sqlite_path": "store.sqlite3"}, StoreBackedConnectorRuntimeStateSourceStrategy),
        ({"type": "postgresql", "dsn": "dbname=umbod"}, StoreBackedConnectorRuntimeStateSourceStrategy),
    ],
)
@pytest.mark.asyncio
async def test_public_mcp_selects_a_projection_source_by_configured_backend(
    storage: dict[str, str],
    expected_strategy: type[HttpConnectorRuntimeStateSourceStrategy | StoreBackedConnectorRuntimeStateSourceStrategy],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deployment = tmp_path / "connectors.json"
    deployment.write_text('{"connectors": []}', encoding="utf-8")
    settings = AppConfig(connector_store=storage)
    runtime = ConfiguredPersistenceRuntimeProvider(InMemoryConnectorStoreConfig()).create()

    class InMemoryProvider:
        def __init__(self, config: PersistenceConfig) -> None:
            assert config == settings.connector_store

        def create(self) -> PersistenceRuntime:
            return runtime

    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    monkeypatch.setattr(public_app, "load_connector_plugins", empty_connector_plugins)
    monkeypatch.setattr(public_app, "ConfiguredPersistenceRuntimeProvider", InMemoryProvider)
    try:
        config = await public_app.load_configured_public_app_config(settings)

        assert isinstance(config.configured_source_strategy, expected_strategy)
    finally:
        await runtime.shutdown()
