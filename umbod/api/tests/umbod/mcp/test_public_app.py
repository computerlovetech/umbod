from unittest.mock import AsyncMock, Mock

import pytest

from umbod.config import AppConfig, InMemoryConnectorStoreConfig, PersistenceConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.core.persistence.runtime import PersistenceReadiness
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.mcp import public_app


@pytest.mark.parametrize("storage", [
    {"type": "inmemory"},
    {"type": "sqlite", "sqlite_path": "store.sqlite3"},
    {"type": "postgresql", "dsn": "dbname=umbod"},
])
@pytest.mark.asyncio
async def test_public_mcp_uses_configured_persistence_for_all_backends(
    storage: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = AppConfig(connector_store=storage)
    runtime = ConfiguredPersistenceRuntimeProvider(InMemoryConnectorStoreConfig()).create()

    class InMemoryProvider:
        def __init__(self, config: PersistenceConfig) -> None:
            assert config == settings.connector_store

        def create(self) -> PersistenceRuntime:
            return runtime

    monkeypatch.setattr(public_app, "ConfiguredPersistenceRuntimeProvider", InMemoryProvider)
    try:
        config = await public_app.load_configured_public_app_config(settings)

        assert config.persistence_runtime is runtime
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_installed_startup_failure_closes_the_ready_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    document = '{"generation":1,"packages":[]}'
    settings = AppConfig(installed_connectors=document)
    runtime = Mock(spec=PersistenceRuntime)
    runtime.readiness = Mock(spec=PersistenceReadiness)
    provider = Mock(spec=ConfiguredPersistenceRuntimeProvider)
    provider.create.return_value = runtime
    monkeypatch.setattr(public_app, "ConfiguredPersistenceRuntimeProvider", Mock(return_value=provider))

    async def fail_delivery(database: object, selection: str) -> None:
        runtime.readiness.ensure_ready.assert_awaited_once()
        runtime.shutdown.assert_not_awaited()
        assert database is runtime.database
        assert selection == document
        raise RuntimeError("delivery stopped")

    monkeypatch.setattr(public_app, "start_installed_connectors", fail_delivery)
    with pytest.raises(RuntimeError, match="delivery stopped"):
        await public_app.load_configured_public_app_config(settings)
    runtime.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_absent_selection_skips_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    reconcile = AsyncMock()
    monkeypatch.setattr(public_app, "start_installed_connectors", reconcile)
    config = await public_app.load_configured_public_app_config(
        AppConfig(connector_store=InMemoryConnectorStoreConfig(), installed_connectors=None),
    )
    try:
        reconcile.assert_not_awaited()
    finally:
        await config.persistence_runtime.shutdown()
