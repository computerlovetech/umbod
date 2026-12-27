from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.support.provider_group_mappings import set_mappings
from umbod.core.callers import AuthenticationProvenance, CallerContext
from umbod.core.filesystem import Principal, PrincipalType
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace,
    NamespaceGroupAccess,
    SaveSharedNamespace,
    SharedNamespaceView,
)
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.groups.models import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.persistence import Database
from umbod.core.system_settings.provider_group_mappings import (
    ProviderGroupMapping,
    create_provider_group_mappings_service,
)
from umbod.infrastructure import create_filesystem_namespace_management
from umbod.rest.authentication.authorization import JwtClaims, JwtVerificationError
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.filesystem.runtime import FilesystemRestRuntime, get_filesystem_runtime


class AcceptedTestVerifier:
    def verify(self, token: str) -> JwtClaims:
        if token not in ("alice", "bob", "outsider", "blank"):
            raise JwtVerificationError()
        return JwtClaims(
            claims={
                "iss": "issuer",
                "sub": token,
                "filesystem_groups": ["team", "team"] if token != "outsider" else [],
                "groups": ["wrong-claim"],
            }
        )


@dataclass
class FilesystemHttp:
    client: TestClient
    app: FastAPI
    root: FastAPI
    runtime: FilesystemRestRuntime


@dataclass
class SeededFilesystemHttp(FilesystemHttp):
    home_id: str


def create_shared_namespace(
    http: FilesystemHttp, access: Literal["read", "read_write"]
) -> SharedNamespaceView:
    database = http.runtime.persistence_runtime.database
    management = create_filesystem_namespace_management(
        database=database, issuer="issuer"
    )
    created = http.client.portal.call(
        management.create,
        CreateSharedNamespace(
            name="Team files",
            groups=[NamespaceGroupAccess(group_id="team", access=access)],
        ),
    )
    assert isinstance(created, SharedNamespaceView)
    return created


def replace_shared_access(
    http: FilesystemHttp,
    namespace: SharedNamespaceView,
    access: Literal["read", "read_write"] | None,
) -> SharedNamespaceView:
    management = create_filesystem_namespace_management(
        database=http.runtime.persistence_runtime.database, issuer="issuer"
    )
    saved = http.client.portal.call(
        management.save,
        namespace.id,
        SaveSharedNamespace(
            expected_revision=namespace.revision,
            name=namespace.name,
            groups=[]
            if access is None
            else [NamespaceGroupAccess(group_id="team", access=access)],
        ),
    )
    assert isinstance(saved, SharedNamespaceView)
    return saved


@contextmanager
def unseeded_filesystem_client(root: FastAPI) -> Iterator[FilesystemHttp]:
    parent = next(
        route.app
        for route in root.routes
        if isinstance(route, Mount) and route.path == "/api/me"
    )
    app = next(
        route.app
        for route in parent.routes
        if isinstance(route, Mount) and route.path == "/filesystem"
    )
    runtime = app.dependency_overrides[get_filesystem_runtime]()

    def trusted_test_caller(request: Request) -> CallerContext:
        return get_caller_context(request).model_copy(
            update={
                "authentication": AuthenticationProvenance.UPSTREAM_VERIFIED,
            }
        )

    app.dependency_overrides[get_caller_context] = trusted_test_caller
    with TestClient(root, headers={"Authorization": "Bearer alice"}) as client:
        yield FilesystemHttp(client, app, root, runtime)


async def _seed_groups(database: Database) -> None:
    await create_group_management(database).register_group(
        RegisterGroup(group_id="team")
    )
    await set_mappings(
        create_provider_group_mappings_service(database),
        (ProviderGroupMapping(external_value="team", group_id="team"),),
    )


async def seed_filesystem(database: Database) -> str:
    home = await DatabaseNamespaceRegistry(database).provision_personal(
        Principal(type=PrincipalType.USER, issuer="issuer", id="alice"),
    )
    await _seed_groups(database)
    return str(home.root_node_id)


@contextmanager
def filesystem_client(root: FastAPI) -> Iterator[FilesystemHttp]:
    with unseeded_filesystem_client(root) as http:
        assert http.client.get("/api/me/filesystem/namespaces").status_code == 200
        http.client.portal.call(_seed_groups, http.runtime.persistence_runtime.database)
        yield http
