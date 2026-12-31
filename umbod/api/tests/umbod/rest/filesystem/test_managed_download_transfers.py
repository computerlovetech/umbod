from collections.abc import Iterator
from dataclasses import dataclass, replace
from uuid import UUID, uuid4

import pytest
from fastapi.responses import StreamingResponse
from starlette.routing import Mount

from tests.support.filesystem.downloads import DirectDownloadContent
from tests.umbod.core.permissions.connector_grants.service_target import ServiceAdapter
from umbod.config import AppConfig
from umbod.core.filesystem import ByteStream, StorageFailure, StorageKey
from umbod.core.filesystem.authorization.binding import TransferAuthority
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.filesystem.content.grants import DownloadGrants
from umbod.core.group_grants.registry import DEFAULT_IDENTITIES, IdentityRegistration, IdentityRegistrations, ManagedCredential
from umbod.core.groups.stores.reads import read_group_instance
from umbod.rest.filesystem.deps import (
    get_filesystem_content, get_filesystem_content_driver, get_filesystem_identity_resolver, get_filesystem_upload_limit,
)
from umbod.rest.filesystem.download_transfers import transfer_download
from umbod.rest.main import create_app

from .http_support import AcceptedTestVerifier, FilesystemHttp, alice_caller, create_shared_namespace, filesystem_client, publish_file
from .test_download_transfers import assert_private, transfer_path


@dataclass(frozen=True)
class _Transfer:
    http: FilesystemHttp
    adapter: ServiceAdapter
    caller: ManagedFilesystemCaller
    grants: DownloadGrants
    node_id: UUID
    revision: int

    def path(self) -> str:
        grant = self.grants.issue(self.caller, self.node_id, self.revision)
        return f"{transfer_path(self.node_id)}?token={grant.token}"


@pytest.fixture
def transfer(filesystem_settings: AppConfig) -> Iterator[_Transfer]:
    settings = filesystem_settings
    settings.admin_authentication.mode = "jwt"
    settings.admin_authentication.jwks_url = "https://issuer.test/keys"
    adapter = ServiceAdapter()
    registration = replace(adapter.registration(), policy=replace(adapter.policy, domains=adapter.policy.domains | {"filesystem"}))
    identities = IdentityRegistrations((*DEFAULT_IDENTITIES.entries, IdentityRegistration(registration, None)))
    app = create_app(settings, user_verifier=AcceptedTestVerifier(), identities=identities)
    with filesystem_client(app) as http:
        database = http.runtime.persistence_runtime.database

        async def caller() -> ManagedFilesystemCaller:
            async with database.read_session() as session:
                team = await read_group_instance(session, "team")
            assert team is not None
            target = await adapter.create(database, uuid4().hex, (team,))
            credential = ManagedCredential(target, adapter.credential_id, "umbod:mcp")
            return ManagedFilesystemCaller(credential, identities.registry, "issuer")

        namespace = create_shared_namespace(http, "read_write")
        node = http.client.portal.call(publish_file, http, namespace.root_node_id, "secret.bin", b"private")
        del http.client.headers["authorization"]
        grants = DownloadGrants.production(settings.filesystem.download_secret)
        yield _Transfer(http, adapter, http.client.portal.call(caller), grants, node.id, node.revision)


def test_mounted_get_uses_configured_registry_and_rechecks_issuance_on_replay(transfer: _Transfer) -> None:
    client = transfer.http.client
    path = transfer.path()
    response = client.get(path)
    assert response.status_code == 200
    assert response.content == b"private"
    assert_private(response)
    transfer.adapter.credential_id = uuid4().hex
    denied = client.get(path, headers={"Authorization": "Bearer alice"})
    assert denied.status_code == 404
    assert denied.json() == {"detail": "Not Found"}
    assert_private(denied)


def test_mounted_get_rejects_foreign_issuance_and_revision(transfer: _Transfer) -> None:
    client = transfer.http.client
    caller = transfer.caller
    foreign = replace(caller, issuer="another")
    wrong_audience = replace(caller, credential=replace(caller.credential, audience="other"))
    for invalid in (
        replace(transfer, caller=foreign), replace(transfer, caller=wrong_audience),
        replace(transfer, revision=transfer.revision + 1),
    ):
        denied = client.get(invalid.path())
        assert denied.status_code == 404
        assert denied.json() == {"detail": "Not Found"}
        assert_private(denied)
    assert client.get(transfer.path()).content == b"private"


class _RevokingStorage(DirectDownloadContent):
    def __init__(self, adapter: ServiceAdapter, before_first: bool) -> None:
        super().__init__()
        self.adapter = adapter
        self.before_first = before_first
        self.closed = False

    async def get(self, key: StorageKey) -> ByteStream:
        try:
            if not self.before_first:
                yield b"pri"
            self.adapter.revoked = True
            yield b"vate"
        finally:
            self.closed = True


def test_revocation_during_first_storage_read_hides_headers_and_closes_source(transfer: _Transfer) -> None:
    driver = _RevokingStorage(transfer.adapter, before_first=True)
    app = next(route.app for route in transfer.http.root.routes if isinstance(route, Mount) and route.path == "/api/filesystem")
    app.dependency_overrides[get_filesystem_content_driver] = lambda: driver
    denied = transfer.http.client.get(transfer.path())
    assert denied.status_code == 404
    assert denied.json() == {"detail": "Not Found"}
    assert "content-disposition" not in denied.headers
    assert_private(denied)
    assert driver.closed


@pytest.mark.parametrize("change", ["managed_revocation", "user_revision"])
def test_authority_loss_between_chunks_aborts_stream_and_closes_storage(transfer: _Transfer, change: str) -> None:
    driver = _RevokingStorage(transfer.adapter, before_first=False)
    runtime = transfer.http.runtime
    content = get_filesystem_content(
        runtime.persistence_runtime.database, get_filesystem_identity_resolver(runtime, registry=transfer.caller.registry), driver,
        get_filesystem_upload_limit(runtime),
    )
    caller = transfer.caller if change == "managed_revocation" else alice_caller()
    grant = transfer.grants.issue(caller, transfer.node_id, transfer.revision)
    verified = transfer.grants.verify(grant.token, transfer.node_id)
    authority = TransferAuthority(transfer.caller.registry, transfer.caller.issuer)

    async def replacement() -> ByteStream:
        yield b"new"

    async def read() -> None:
        response = await transfer_download(transfer.node_id, verified, content, authority)
        assert isinstance(response, StreamingResponse)
        assert await anext(response.body_iterator) == b"pri"
        if change == "user_revision":
            await content.replace_content(caller, transfer.node_id, replacement(), expected_revision=transfer.revision)
        with pytest.raises(StorageFailure, match="Filesystem operation failed"):
            await anext(response.body_iterator)

    transfer.http.client.portal.call(read)
    assert driver.closed
