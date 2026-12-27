import logging
import sys
from pathlib import Path

import pytest

from umbod.config import AppConfig, InMemoryConnectorStoreConfig
from umbod.mcp.public_app import load_configured_public_app_config


@pytest.mark.asyncio
@pytest.mark.parametrize(("document", "outcome"), [
    (None, None),
    ("", "invalid_selection"),
    ('{"generation":1,"packages":[]}', "applied"),
])
async def test_configured_startup_reconciles_only_explicit_delivery_without_importing_packages(
    document: str | None,
    outcome: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    distribution = tmp_path / "trap-1.0.dist-info"
    distribution.mkdir()
    (distribution / "entry_points.txt").write_text("[umbod.connectors]\ntrap = startup_trap:register\n")
    package = tmp_path / "startup_trap"
    package.mkdir()
    marker = tmp_path / "imported"
    (package / "__init__.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\nraise RuntimeError('unexpected import')\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    initial_paths = tuple(sys.path)
    if document is None:
        monkeypatch.delenv("UMBOD_INSTALLED_CONNECTORS", raising=False)
    else:
        monkeypatch.setenv("UMBOD_INSTALLED_CONNECTORS", document)
    caplog.set_level(logging.INFO)
    config = await load_configured_public_app_config(AppConfig(connector_store=InMemoryConnectorStoreConfig()))
    try:
        assert not marker.exists()
        assert tuple(sys.path) == initial_paths
        prefix = "Installed connector reconciliation: "
        messages = [message for message in caplog.messages if message.startswith(prefix)]
        assert messages == ([] if outcome is None else [prefix + outcome])
    finally:
        await config.persistence_runtime.shutdown()
