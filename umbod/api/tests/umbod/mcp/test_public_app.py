from pathlib import Path

import pytest

from tests.mcp_fixtures import empty_connector_plugins
from umbod.config import AppConfig, InMemoryConnectorStoreConfig, PersistenceConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.mcp import public_app
from umbod.mcp.runtime_options import ConnectorRuntimeSourceStores


@pytest.mark.parametrize("storage", [
    {"type": "inmemory"},
    {"type": "sqlite", "sqlite_path": "store.sqlite3"},
    {"type": "postgresql", "dsn": "dbname=umbod"},
])
@pytest.mark.asyncio
async def test_public_mcp_uses_configured_persistence_without_external_source_stores(
    storage: dict[str, str],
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

        assert config.persistence_runtime is runtime
        assert config.source_stores == ConnectorRuntimeSourceStores()
    finally:
        await runtime.shutdown()
