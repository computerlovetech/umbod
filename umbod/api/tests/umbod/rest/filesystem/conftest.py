from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI

from umbod.config import AppConfig, InMemoryConnectorStoreConfig, PersistenceConfig
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from tests.support.personal_applications import personal_application
from umbod.rest.main import create_app
from .http_support import (
    AcceptedTestVerifier,
    FilesystemHttp,
    SeededFilesystemHttp,
    filesystem_client,
    seed_filesystem,
    unseeded_filesystem_client,
)


@pytest.fixture
def filesystem_upload_max_bytes(request: pytest.FixtureRequest) -> int:
    return getattr(request, "param", 10 * 1024 * 1024)


@pytest.fixture
def filesystem_persistence_config() -> InMemoryConnectorStoreConfig:
    return InMemoryConnectorStoreConfig()


@pytest.fixture(scope="session")
def filesystem_deployment_configuration(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("filesystem-deployment") / "deployment.json"
    path.write_text('{"connectors": []}', encoding="utf-8")
    return path


@pytest.fixture
def filesystem_settings(
    filesystem_deployment_configuration: Path, monkeypatch: pytest.MonkeyPatch,
    filesystem_upload_max_bytes: int, filesystem_persistence_config: PersistenceConfig,
    filesystem_personal_enabled: bool,
) -> AppConfig:
    monkeypatch.setenv(
        "UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(filesystem_deployment_configuration),
    )
    return AppConfig(
        rest={"metrics_enabled": False},
        filesystem={"upload_max_bytes": filesystem_upload_max_bytes},
        connector_store=filesystem_persistence_config,
        personal_connections={"enabled": filesystem_personal_enabled, "identity_namespace": "test:filesystem"},
        oidc={"issuer_url": "issuer"},
        mcp={"auth_mode": "oidc", "permission_group_claim": "filesystem_groups"},
    )


@pytest.fixture
def filesystem_personal_enabled(request: pytest.FixtureRequest) -> bool:
    return getattr(request, "param", False)


def _create_filesystem_app(settings: AppConfig) -> FastAPI:
    runtime = ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    return personal_application(settings, runtime, AcceptedTestVerifier())


@pytest.fixture
def filesystem_unseeded_http(filesystem_settings: AppConfig) -> Iterator[FilesystemHttp]:
    with unseeded_filesystem_client(_create_filesystem_app(filesystem_settings)) as http:
        yield http


@pytest.fixture
def filesystem_http(filesystem_unseeded_http: FilesystemHttp) -> SeededFilesystemHttp:
    http = filesystem_unseeded_http
    home_id = http.client.portal.call(seed_filesystem, http.runtime.persistence_runtime.database)
    return SeededFilesystemHttp(http.client, http.app, http.root, http.runtime, home_id)


@pytest.fixture
def filesystem_full_http(filesystem_settings: AppConfig) -> Iterator[FilesystemHttp]:
    root = create_app(filesystem_settings, [], user_verifier=AcceptedTestVerifier())
    with filesystem_client(root) as http:
        yield http
