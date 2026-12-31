from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.support.provider_group_mappings import set_mappings
from umbod.core.callers import AuthenticationProvenance, CallerContext, CallerSnapshot, GroupMembership
from umbod.core.filesystem import ByteStream, NodeMetadata, Principal, PrincipalType, UnspecifiedContentType
from umbod.core.filesystem.browsing import NodeSummary
from tests.support.filesystem.namespaces import namespace_access
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace,
    SaveSharedNamespace,
    SharedNamespaceView,
)
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.groups.models import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.persistence import Database
from umbod.core.system_settings.provider_group_mappings import (
    ProviderGroupMapping,
    create_provider_group_mappings_service,
)
from umbod.infrastructure import create_filesystem_namespace_management
from umbod.rest.authentication.authorization import JwtClaims, JwtVerificationError
from umbod.rest.authentication.caller import caller_context_from_claims
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.filesystem import deps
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


def alice_caller() -> CallerSnapshot:
    claims = AcceptedTestVerifier().verify("alice")
    return CallerSnapshot(
        caller=caller_context_from_claims(claims, AuthenticationProvenance.UPSTREAM_VERIFIED),
        groups=GroupMembership(group_ids=("team",)),
    )


async def publish_file(http: FilesystemHttp, parent_id: UUID, name: str, payload: bytes) -> NodeSummary:
    async def stream() -> ByteStream:
        yield payload

    caller = alice_caller()
    runtime = http.runtime
    uploads = deps.get_filesystem_uploads(
        runtime.persistence_runtime.database, deps.get_filesystem_identity_resolver(runtime, registry=DEFAULT_TARGET_REGISTRY),
        runtime.content, deps.get_filesystem_upload_limit(runtime), deps.get_filesystem_upload_clock(),
    )
    content_type = "application/octet-stream"
    metadata = NodeMetadata(content_type=content_type, attributes={})
    upload = await uploads.begin(caller, parent_id, name, metadata, len(payload))
    await uploads.put(caller, upload.id, content_type, stream())
    result = await uploads.complete(caller, upload.id)
    assert result.created
    return result.node


def create_directory(http: FilesystemHttp, parent_id: UUID) -> NodeSummary:
    metadata = NodeMetadata(content_type=UnspecifiedContentType(), attributes={"label": "safe"})
    return create_named_directory(http, parent_id, "child", metadata)


def create_named_directory(
    http: FilesystemHttp, parent_id: UUID, name: str, metadata: NodeMetadata,
) -> NodeSummary:
    creation = deps.get_filesystem_creation(
        http.runtime.persistence_runtime.database, deps.get_filesystem_identity_resolver(http.runtime, registry=DEFAULT_TARGET_REGISTRY),
    )
    return http.client.portal.call(creation.create_directory, alice_caller(), parent_id, name, metadata)


def caller_node_json(http: FilesystemHttp, node: NodeSummary) -> dict[str, object]:
    access = deps.get_filesystem_access(
        http.runtime.persistence_runtime.database, deps.get_filesystem_identity_resolver(http.runtime, registry=DEFAULT_TARGET_REGISTRY),
    )
    summary = http.client.portal.call(access.enrich_nodes, alice_caller(), [node])[0]
    return summary.model_dump(mode="json")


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
            access_changes=[http.client.portal.call(namespace_access, database, "team", access)],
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
            access_changes=[http.client.portal.call(namespace_access, http.runtime.persistence_runtime.database, "team", access or "none")],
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
