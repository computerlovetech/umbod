import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from umbod.cli import cleanup as cleanup_module
from umbod.cli.main import app
from umbod.config import AppConfig, InMemoryConnectorStoreConfig


@pytest.mark.parametrize(
    ("store", "exit_code", "message"),
    [
        ("inmemory", 2, "Cleanup requires persistent storage; it cannot clean server memory."),
        ("private-invalid-store", 1, "Cleanup failed. Check configuration and sanitized diagnostics."),
    ],
)
def test_cleanup_distinguishes_storage_eligibility_from_configuration_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: str, exit_code: int, message: str,
) -> None:
    for name in tuple(os.environ):
        if name.upper().startswith("UMBOD_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "cleanup-test-root")
    if store == "inmemory":
        settings = AppConfig(connector_store=InMemoryConnectorStoreConfig())
        monkeypatch.setattr(cleanup_module, "load_app_config", Mock(return_value=settings))
    else:
        monkeypatch.setenv("UMBOD_CONNECTOR_STORE", store)
    flushes: list[None] = []

    def configure_logging(app_name: str, log_level: str) -> None:
        return None

    def flush_logging() -> None:
        flushes.append(None)

    monkeypatch.setattr(cleanup_module, "configure_logging", configure_logging)
    monkeypatch.setattr(cleanup_module, "flush_logging", flush_logging)

    result = CliRunner().invoke(app, ["cleanup"])

    assert result.exit_code == exit_code
    assert message in result.stderr
    assert "private-invalid-store" not in result.output
    assert flushes == [None]
