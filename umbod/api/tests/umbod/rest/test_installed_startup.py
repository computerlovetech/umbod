import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Never
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from tests.support.connector_sources import write_record
from umbod import installed_startup
from umbod.cli.main import app
from umbod.config import AppConfig, load_server_app_config
from umbod.core.connectors.sdk.draft_validation.ports import DraftValidatorStartupUnavailable
from umbod.mcp import public_app
from umbod.rest.main import create_app


def _selection(root: Path) -> str:
    source = Path(__file__).parents[1] / "infrastructure/sdk_connectors/fixtures/hallo_world.py"
    entry = source.read_text(encoding="utf-8")
    info = root / "local_greeter-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: Local-Greeter\nVersion: 1.0\nRequires-Dist: umbod-sdk>=0.1.0\n")
    (info / "entry_points.txt").write_text("[umbod.connectors]\ntrap = greeter:load\n")
    declarations = []
    for directory in ("greeter", "ignored"):
        package = root / directory
        package.mkdir()
        (package / "__init__.py").write_text(
            f"from pathlib import Path\nPath({str(root / 'imported')!r}).touch()\nraise RuntimeError('host import')\n"
        )
        (package / "connector.py").write_text(entry.replace("hallo_world", directory))
        declarations.append({"directory": directory, "files": ["connector.py"]})
    (info / "extra_metadata").mkdir()
    (info / "extra_metadata/umbod-sources.json").write_text(json.dumps({"version": 1, "connectors": declarations}))
    write_record(info)
    package_config = {"name": "local-greeter", "dist_info": str(info), "directories": ["greeter"]}
    return json.dumps({"generation": 1, "packages": [package_config]})


def _unavailable_validator(*, max_processes: int, deadline_seconds: float) -> Never:
    raise DraftValidatorStartupUnavailable


def _settings(root: Path) -> AppConfig:
    settings = load_server_app_config(str(root / ".env"))
    settings.rest.metrics_enabled = False
    settings.mcp.metrics_enabled = False
    return settings


def _inventory(settings: AppConfig) -> list[dict[str, object]]:
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/admin/connectors/inventory?kind=sdk").raise_for_status()
        return response.json()["items"][0]["connectors"]


def _start_mcp(settings: AppConfig) -> None:
    with TestClient(asyncio.run(public_app.create_configured_production_app(settings))) as client:
        assert client.get("/system/health").status_code == 200


def test_local_serve_selects_only_explicit_sources_and_preserves_existing_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path.resolve()
    distribution = root / "distribution"
    distribution.mkdir()
    selection = root / "selection.json"
    document = _selection(distribution)
    selection.write_text(document)
    data = root / "state"
    monkeypatch.setenv("UMBOD_INSTALLED_CONNECTORS", '{"generation":2,"packages":[]}')
    monkeypatch.setattr("umbod.hosting.frontend.validate_frontend_assets", Mock(return_value=root))
    monkeypatch.setattr("umbod.hosting.logging.mcp.configure_mcp_logging", Mock())
    serve = AsyncMock()
    monkeypatch.setattr("umbod.hosting.local.runtime.serve_local_runtime", serve)
    command = ["local", "serve", "--data-dir", str(data)]
    before = sys.path.copy()
    environment = dict(os.environ)

    initial = CliRunner().invoke(app, command)
    assert initial.exit_code == 0, initial.output
    serve.assert_awaited_once()
    assert serve.await_args.args[0].installed_connectors is None
    prior = data / "connectors.json"
    assert not prior.exists()
    prior.write_bytes(b"not valid json")
    secret = (data / "root-secret").read_bytes()

    serve.reset_mock()
    selected = CliRunner().invoke(app, [*command, "--installed-connectors", str(selection)])
    assert selected.exit_code == 0, selected.output
    serve.assert_awaited_once()
    settings = serve.await_args.args[0]
    assert settings.installed_connectors == document
    row, = _inventory(settings)
    assert row["installation"]["directory"] == "greeter"
    assert row["status"] == "unconfigured"
    assert sys.path == before
    assert dict(os.environ) == environment
    assert not (distribution / "imported").exists()
    assert prior.read_bytes() == b"not valid json"
    assert (data / "root-secret").read_bytes() == secret
    assert selection.read_text() == document


@pytest.mark.parametrize("mcp_first", [False, True])
def test_configured_workers_reconcile_once_and_keep_installed_state_on_invalid_restart(
    mcp_first: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path.resolve()
    monkeypatch.setenv("UMBOD_DATA_DIR", str(root))
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "test-root")
    monkeypatch.setenv("UMBOD_MCP_MESSAGING_TRANSPORT", "sql")
    distribution = root / "distribution"
    distribution.mkdir()
    document = _selection(distribution)
    monkeypatch.setenv("UMBOD_INSTALLED_CONNECTORS", document)
    trap = root / "host"
    info = trap / "trap-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: trap\nVersion: 1.0\n")
    (info / "entry_points.txt").write_text("[umbod.connectors]\ntrap = host_trap:load\n")
    (trap / "host_trap.py").write_text(
        f"from pathlib import Path\nPath({str(root / 'loaded')!r}).touch()\n"
        "def load() -> None:\n    raise RuntimeError('factory called')\n"
    )
    monkeypatch.syspath_prepend(str(trap))
    before = sys.path.copy()
    caplog.set_level(logging.INFO, logger="umbod.structured")

    if mcp_first:
        _start_mcp(_settings(root))
    rows = _inventory(_settings(root))
    if not mcp_first:
        _start_mcp(_settings(root))

    assert len(rows) == 1
    assert rows[0]["status"] == "unconfigured"
    assert rows[0]["configured"] is False
    installation = {
        "distribution": "local-greeter", "directory": "greeter", "delivery_generation": 1,
        "delivery_status": "current", "revision_enabled": True,
    }
    assert rows[0]["installation"] == installation
    assert caplog.messages.count("Installed connector reconciliation: applied") == 1
    assert caplog.messages.count("Installed connector reconciliation: unchanged") == 1

    monkeypatch.delenv("UMBOD_INSTALLED_CONNECTORS")
    _start_mcp(_settings(root))
    assert _inventory(_settings(root)) == rows
    assert sum(message.startswith("Installed connector reconciliation:") for message in caplog.messages) == 2

    monkeypatch.setenv("UMBOD_INSTALLED_CONNECTORS", '{"generation":2,"packages":[],"secret":"/private/sentinel"}')
    _start_mcp(_settings(root))
    assert _inventory(_settings(root)) == rows
    assert caplog.messages.count("Installed connector reconciliation: invalid_selection") == 2
    assert sys.path == before
    assert not (distribution / "imported").exists()
    assert not (root / "loaded").exists()
    assert "/private/sentinel" not in repr([vars(record) for record in caplog.records])
    assert str(distribution / "local_greeter-1.0.dist-info") not in caplog.text

    monkeypatch.setenv("UMBOD_INSTALLED_CONNECTORS", json.dumps({**json.loads(document), "generation": 2}))
    info = distribution / "local_greeter-1.0.dist-info"
    metadata = info / "METADATA"
    original = metadata.read_bytes()
    metadata.write_bytes(original + b"Requires-Dist: unsupported-runtime\n")
    write_record(info)
    rejected, = _inventory(_settings(root))
    assert rejected["id"] == rows[0]["id"]
    assert rejected["installation"] == {**installation, "delivery_status": "failed", "delivery_generation": 2}

    metadata.write_bytes(original)
    write_record(info)
    monkeypatch.setenv("UMBOD_INSTALLED_CONNECTORS", json.dumps({**json.loads(document), "generation": 3}))
    monkeypatch.setattr(installed_startup, "open_sdk_draft_validator", _unavailable_validator)
    failed, = _inventory(_settings(root))
    assert failed["id"] == rows[0]["id"]
    assert failed["installation"] == {**installation, "delivery_status": "failed", "delivery_generation": 3}
