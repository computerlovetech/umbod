from time import monotonic_ns
from uuid import UUID, uuid4

import pytest
from httpx2 import ASGITransport, AsyncClient, Response
from starlette.routing import Mount

from tests.support.access_logging import MemoryAccessLogSink
from tests.support.filesystem.downloads import DirectDownloadContent
from umbod.config import AppConfig
from umbod.core.access_logging import AccessLogTransformation
from umbod.core.access_logging.adapters.asgi import AccessLogMiddleware
from umbod.core.access_logging.adapters.routing import RegisteredRouteTemplates
from umbod.core.callers import AuthenticationProvenance
from umbod.core.filesystem import ByteStream, ContentDriver, NodeMetadata
from umbod.core.filesystem.content.grants import DownloadGrants
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.rest.authentication.caller import caller_context_from_claims
from umbod.rest.filesystem.deps import (
    get_filesystem_content, get_filesystem_content_driver, get_filesystem_identity_resolver, get_filesystem_upload_limit,
)

from .http_support import (
    AcceptedTestVerifier, SeededFilesystemHttp, alice_caller, create_shared_namespace, publish_file, replace_shared_access,
)


@pytest.fixture
def filesystem_settings(filesystem_settings: AppConfig) -> AppConfig:
    filesystem_settings.admin_authentication.mode = "jwt"
    filesystem_settings.admin_authentication.jwks_url = "https://issuer.test/keys"
    return filesystem_settings


def transfer_path(node_id: UUID) -> str:
    return f"/api/filesystem/downloads/{node_id}/transfer"


def issued_path(http: SeededFilesystemHttp, payload: bytes) -> str:
    node = http.client.portal.call(publish_file, http, UUID(http.home_id), "file.bin", payload)
    grant = DownloadGrants.production(http.runtime.settings.filesystem.download_secret).issue(alice_caller(), node.id, node.revision)
    return f"{transfer_path(node.id)}?token={grant.token}"


def assert_private(response: Response) -> None:
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "location" not in response.headers


@pytest.mark.parametrize("payload", [b"", b"\x00\xff", b"x" * (2**20 + 1)], ids=["empty", "binary", "large"])
def test_repeated_get_without_credentials_streams_private_attachment(
    filesystem_http: SeededFilesystemHttp, payload: bytes,
) -> None:
    url = issued_path(filesystem_http, payload)
    client = filesystem_http.client
    del client.headers["authorization"]
    for _ in range(2):
        response = client.get(url, follow_redirects=False)
        assert response.status_code == 200
        assert response.content == payload
        assert response.headers["content-length"] == str(len(payload))
        assert response.headers["content-type"] == "application/octet-stream"
        assert response.headers["content-disposition"].startswith("attachment;")
        assert_private(response)


def test_invalid_grants_are_not_rescued_by_ambient_credentials_or_logged(
    filesystem_http: SeededFilesystemHttp,
) -> None:
    http = filesystem_http
    url = issued_path(http, b"private")
    path, query = url.split("?")
    logs = MemoryAccessLogSink()
    app = AccessLogMiddleware(
        http.root, AccessLogTransformation(logs), RegisteredRouteTemplates(http.root.routes), monotonic_ns,
        lambda: pytest.fail("access logging failed"),
    )

    async def request(target: str) -> Response:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            return await client.get(target, headers={"Authorization": "Bearer alice", "Cookie": "session=alice"})

    for target in (path, f"{url}&{query}", f"{path}?token=private-invalid", f"{transfer_path(uuid4())}?{query}"):
        response = http.client.portal.call(request, target)
        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}
        assert_private(response)
    assert http.client.portal.call(request, url).content == b"private"
    assert len(logs.records) == 5
    assert query.removeprefix("token=") not in repr(logs.records)
    assert "private" not in repr(logs.records)
    assert path not in repr(logs.records)


def test_revoking_the_grantees_access_denies_redemption_even_with_owner_credentials(
    filesystem_http: SeededFilesystemHttp,
) -> None:
    http = filesystem_http
    namespace = create_shared_namespace(http, "read_write")
    node = http.client.portal.call(publish_file, http, namespace.root_node_id, "shared", b"private")
    caller = caller_context_from_claims(AcceptedTestVerifier().verify("bob"), AuthenticationProvenance.UPSTREAM_VERIFIED)
    bob = alice_caller().model_copy(update={"caller": caller})
    grant = DownloadGrants.production(http.runtime.settings.filesystem.download_secret).issue(bob, node.id, node.revision)
    url = f"{transfer_path(node.id)}?token={grant.token}"
    assert http.client.get(url).content == b"private"
    replace_shared_access(http, namespace, None)
    response = http.client.get(url)
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert_private(response)


def test_only_exact_get_bypasses_authentication(filesystem_http: SeededFilesystemHttp) -> None:
    client = filesystem_http.client
    del client.headers["authorization"]
    path = transfer_path(uuid4())
    for method, target in (
        ("HEAD", path), ("PUT", path), ("POST", path), ("GET", path + "/"), ("GET", path + "/more"),
        ("GET", "/api/filesystem/downloads/bad/transfer"), ("GET", "/api/filesystem/openapi.json"),
    ):
        assert client.request(method, target, follow_redirects=False).status_code == 401


@pytest.fixture
def direct_driver(filesystem_http: SeededFilesystemHttp) -> DirectDownloadContent:
    http = filesystem_http
    transfer = next(route.app for route in http.root.routes if isinstance(route, Mount) and route.path == "/api/filesystem")
    driver = DirectDownloadContent()

    def provide_driver() -> ContentDriver:
        return driver

    transfer.dependency_overrides[get_filesystem_content_driver] = provide_driver
    return driver


def test_unresolved_grant_identity_denies_access_before_storage_even_with_owner_credentials(
    filesystem_http: SeededFilesystemHttp, direct_driver: DirectDownloadContent,
) -> None:
    http = filesystem_http
    node = http.client.portal.call(publish_file, http, UUID(http.home_id), "file.bin", b"private")
    owner = alice_caller()
    context = owner.caller.model_copy(update={"authentication": AuthenticationProvenance.LOCAL_SIMULATION})
    unresolved = owner.model_copy(update={"caller": context})
    grants = DownloadGrants.production(http.runtime.settings.filesystem.download_secret)
    grant = grants.issue(unresolved, node.id, node.revision)
    response = http.client.get(transfer_path(node.id), params={"token": grant.token})
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert_private(response)
    assert direct_driver.read_keys == []


def test_delegation_streams_instead_of_signing_and_checks_revision_before_reading(
    filesystem_http: SeededFilesystemHttp, direct_driver: DirectDownloadContent,
) -> None:
    http = filesystem_http
    runtime = http.runtime
    content = get_filesystem_content(
        runtime.persistence_runtime.database, get_filesystem_identity_resolver(runtime, registry=DEFAULT_TARGET_REGISTRY), direct_driver,
        get_filesystem_upload_limit(runtime),
    )

    async def stream() -> ByteStream:
        yield b"private"

    node = http.client.portal.call(
        content.upload, alice_caller(), UUID(http.home_id), "file.bin",
        NodeMetadata(content_type="text/plain", attributes={}), stream(),
    )
    grants = DownloadGrants.production(runtime.settings.filesystem.download_secret)
    stale = grants.issue(alice_caller(), node.id, node.revision + 1)
    response = http.client.get(transfer_path(node.id), params={"token": stale.token})
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert_private(response)
    assert direct_driver.read_keys == []

    current = grants.issue(alice_caller(), node.id, node.revision)
    response = http.client.get(transfer_path(node.id), params={"token": current.token}, follow_redirects=False)
    assert response.status_code == 200
    assert response.content == b"private"
    assert_private(response)
    assert len(direct_driver.read_keys) == 1
    assert direct_driver.download_requests == []


def test_unavailable_bytes_return_private_storage_failure(
    filesystem_http: SeededFilesystemHttp, direct_driver: DirectDownloadContent,
) -> None:
    response = filesystem_http.client.get(issued_path(filesystem_http, b"private"), follow_redirects=False)
    assert response.status_code == 500
    assert response.json()["detail"] == {"code": "filesystem_storage_failure", "message": "Filesystem operation failed."}
    assert_private(response)
    assert len(direct_driver.read_keys) == 1
    assert direct_driver.download_requests == []
