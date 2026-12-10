import os
import shutil
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

import pytest
from fastapi.testclient import TestClient

from umbod.config import AppConfig
from umbod.core.harness_plugins.rendering import Harness
from umbod.rest.main import create_app


@dataclass(frozen=True)
class BashInstallerAssets:
    source: str
    files: tuple[tuple[str, bytes], ...]
    api_origin: str


def _installer_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors": []}')
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    return AppConfig(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "jwt", "environment": "development"},
        endpoints={"mcp_base_url": "https://configured.test/team/"},
    )


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    return _installer_settings(tmp_path, monkeypatch)


@pytest.fixture
def client(settings: AppConfig) -> Iterator[TestClient]:
    with TestClient(create_app(settings, [])) as client:
        yield client


def _download_bash_installer(client: TestClient, harness: Harness, api_origin: str) -> BashInstallerAssets:
    base = f"/api/install/v1/{harness}"
    source = client.get(f"{base}/install.sh").raise_for_status().text
    files = tuple(
        (name, client.get(f"{base}/{name}").raise_for_status().content)
        for name in ("package.zip", "package.sha256", "marketplace.txt", "endpoint.txt")
    )
    return BashInstallerAssets(source, files, api_origin)


@pytest.fixture(scope="module")
def bash_installers(tmp_path_factory: pytest.TempPathFactory) -> Mapping[Harness, BashInstallerAssets]:
    if os.name != "posix" or not shutil.which("bash"):
        pytest.skip("Bash installer requires a POSIX environment")
    with pytest.MonkeyPatch.context() as monkeypatch:
        configuration = _installer_settings(tmp_path_factory.mktemp("bash-installers"), monkeypatch)
        api_origin = configuration.endpoints.api_base_url.rstrip("/")
        with TestClient(create_app(configuration, [])) as client:
            harnesses: tuple[Harness, ...] = ("claude-code", "codex")
            return MappingProxyType({harness: _download_bash_installer(client, harness, api_origin) for harness in harnesses})


