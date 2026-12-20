from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from umbod.core.filesystem import Principal, PrincipalType
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.groups.models import RegisterGroup
from umbod.core.persistence import Database
from tests.support.provider_group_mappings import set_mappings
from umbod.core.system_settings.provider_group_mappings import (
    ProviderGroupMapping,
    create_provider_group_mappings_service,
)
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceGroupAccess, SaveSharedNamespace, SharedNamespaceView
from umbod.infrastructure import create_filesystem_namespace_management

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.config import AppConfig, InMemoryConnectorStoreConfig, PersistenceConfig
from umbod.core.callers import AuthenticationProvenance, CallerContext
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.rest.authentication.authorization import JwtClaims, JwtVerificationError
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.filesystem.runtime import FilesystemRestRuntime, get_filesystem_runtime
from tests.support.personal_applications import personal_application
from umbod.rest.main import create_app


class AcceptedTestVerifier:
    def verify(self, token: str) -> JwtClaims:
        if token not in ("alice", "bob", "outsider", "blank"):
            raise JwtVerificationError()
        return JwtClaims(claims={
            "iss": "issuer", "sub": token,
            "filesystem_groups": ["team", "team"] if token != "outsider" else [],
            "groups": ["wrong-claim"],
        })


@dataclass
class FilesystemHttp:
    client: TestClient
    app: FastAPI
    root: FastAPI
    runtime: FilesystemRestRuntime


@dataclass
class SeededFilesystemHttp(FilesystemHttp):
    home_id: str


def create_shared_namespace(http: FilesystemHttp, access: Literal["read", "read_write"]) -> SharedNamespaceView:
    database = http.runtime.persistence_runtime.database
    management = create_filesystem_namespace_management(database=database, issuer="issuer")
    created = http.client.portal.call(management.create, CreateSharedNamespace(
        name="Team files", groups=[NamespaceGroupAccess(group_id="team", access=access)],
    ))
    assert isinstance(created, SharedNamespaceView)
    return created


def replace_shared_access(http: FilesystemHttp, namespace: SharedNamespaceView, access: Literal["read", "read_write"] | None) -> SharedNamespaceView:
    management = create_filesystem_namespace_management(database=http.runtime.persistence_runtime.database, issuer="issuer")
    saved = http.client.portal.call(management.save, namespace.id, SaveSharedNamespace(
        expected_revision=namespace.revision, name=namespace.name,
        groups=[] if access is None else [NamespaceGroupAccess(group_id="team", access=access)],
    ))
    assert isinstance(saved, SharedNamespaceView)
    return saved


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


@contextmanager
def _unseeded_filesystem_client(root: FastAPI) -> Iterator[FilesystemHttp]:
    parent = next(route.app for route in root.routes if isinstance(route, Mount) and route.path == "/api/me")
    app = next(route.app for route in parent.routes if isinstance(route, Mount) and route.path == "/filesystem")
    runtime = app.dependency_overrides[get_filesystem_runtime]()

    def trusted_test_caller(request: Request) -> CallerContext:
        return get_caller_context(request).model_copy(update={
            "authentication": AuthenticationProvenance.UPSTREAM_VERIFIED,
        })

    app.dependency_overrides[get_caller_context] = trusted_test_caller
    with TestClient(root, headers={"Authorization": "Bearer alice"}) as client:
        yield FilesystemHttp(client, app, root, runtime)


async def _seed_groups(database: Database) -> None:
    await create_group_management(database).register_group(RegisterGroup(group_id="team"))
    await set_mappings(
        create_provider_group_mappings_service(database),
        (ProviderGroupMapping(external_value="team", group_id="team"),),
    )


async def _seed_filesystem(database: Database) -> str:
    home = await DatabaseNamespaceRegistry(database).provision_personal(
        Principal(type=PrincipalType.USER, issuer="issuer", id="alice"),
    )
    await _seed_groups(database)
    return str(home.root_node_id)


@pytest.fixture
def filesystem_unseeded_http(filesystem_settings: AppConfig) -> Iterator[FilesystemHttp]:
    with _unseeded_filesystem_client(_create_filesystem_app(filesystem_settings)) as http:
        yield http


@pytest.fixture
def filesystem_http(filesystem_unseeded_http: FilesystemHttp) -> SeededFilesystemHttp:
    http = filesystem_unseeded_http
    home_id = http.client.portal.call(_seed_filesystem, http.runtime.persistence_runtime.database)
    return SeededFilesystemHttp(http.client, http.app, http.root, http.runtime, home_id)


@contextmanager
def _filesystem_client(root: FastAPI) -> Iterator[FilesystemHttp]:
    with _unseeded_filesystem_client(root) as http:
        assert http.client.get("/api/me/filesystem/namespaces").status_code == 200
        http.client.portal.call(_seed_groups, http.runtime.persistence_runtime.database)
        yield http


@pytest.fixture
def filesystem_full_http(filesystem_settings: AppConfig) -> Iterator[FilesystemHttp]:
    root = create_app(filesystem_settings, [], user_verifier=AcceptedTestVerifier())
    with _filesystem_client(root) as http:
        yield http
