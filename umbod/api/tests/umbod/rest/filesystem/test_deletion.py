from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request

from umbod.core.filesystem import ByteStream, NodeMetadata
from umbod.core.filesystem.browsing import NodeSummary
from umbod.infrastructure import create_access_control_driver
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.filesystem import deps
from umbod.rest.filesystem.deletion import expected_revision
from umbod.rest.filesystem.deps import get_filesystem_content_driver

from .http_support import FilesystemHttp, SeededFilesystemHttp, alice_caller, caller_node_json, create_directory
from .test_content import RecordingContentDriver, begin_upload
from .test_http_contract import BASE


async def publish_file(http: FilesystemHttp, parent_id: UUID, name: str, payload: bytes) -> NodeSummary:
    async def stream() -> ByteStream:
        yield payload

    caller = alice_caller()
    runtime = http.runtime
    uploads = deps.get_filesystem_uploads(
        runtime.persistence_runtime.database, deps.get_filesystem_identity_resolver(runtime),
        runtime.content, deps.get_filesystem_upload_limit(runtime), deps.get_filesystem_upload_clock(),
    )
    content_type = "application/octet-stream"
    metadata = NodeMetadata(content_type=content_type, attributes={})
    upload = await uploads.begin(caller, parent_id, name, metadata, len(payload))
    await uploads.put(caller, upload.id, content_type, stream())
    result = await uploads.complete(caller, upload.id)
    assert result.created
    return result.node


@pytest.fixture
def published_file(filesystem_http: SeededFilesystemHttp) -> dict[str, object]:
    node = filesystem_http.client.portal.call(
        publish_file, filesystem_http, UUID(filesystem_http.home_id), "file.bin", b"payload",
    )
    return caller_node_json(filesystem_http, node)


def test_file_etag_options_and_permanent_removal_without_content_io(
    filesystem_http: FilesystemHttp, published_file: dict[str, object],
) -> None:
    client = filesystem_http.client
    path = f"{BASE}/nodes/{published_file['id']}"
    before = client.get(path)
    etag = before.headers["etag"]
    assert etag == f'"{published_file["revision"]}"'
    driver = RecordingContentDriver()

    def provide_driver() -> RecordingContentDriver:
        return driver

    filesystem_http.app.dependency_overrides[get_filesystem_content_driver] = provide_driver
    policies = create_access_control_driver(database=filesystem_http.runtime.persistence_runtime.database)
    node_id = UUID(str(published_file["id"]))
    owner = client.portal.call(policies.get_owner, node_id)
    grants = client.portal.call(policies.list_grants, node_id)
    options = client.options(path)
    assert options.status_code == 204 and options.content == b""
    assert set(options.headers["allow"].split(", ")) == {"GET", "DELETE", "PATCH", "OPTIONS"}
    assert options.headers["cache-control"] == "no-store"
    assert client.get(path).json() == before.json()
    assert client.portal.call(policies.get_owner, node_id) == owner
    assert client.portal.call(policies.list_grants, node_id) == grants
    response = client.delete(path, headers={"If-Match": etag})
    assert response.status_code == 204 and response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert driver.uploads == driver.downloads == 0
    assert client.get(path).status_code == 403
    assert client.delete(path, headers={"If-Match": etag}).status_code == 403
    assert client.options(path).status_code == 403


@pytest.mark.parametrize("revision", [
    '2', '"0"', '"-1"', 'W/"2"', '*', '"2", "3"', '"02"', '"abc"', '',
    pytest.param('"' + '9' * 5000 + '"', id="oversized-revision"),
])
def test_delete_rejects_unsupported_conditional_forms(revision: str) -> None:
    request = Request({"type": "http", "headers": [(b"if-match", revision.encode("ascii"))]})
    with pytest.raises(HTTPException) as error:
        expected_revision(request)
    assert error.value.status_code == 422
    assert error.value.detail[0]["loc"] == ["header", "If-Match"]


def test_missing_duplicate_malformed_and_stale_preconditions(
    filesystem_http: FilesystemHttp, published_file: dict[str, object],
) -> None:
    client = filesystem_http.client
    path = f"{BASE}/nodes/{published_file['id']}"
    revision = published_file["revision"]
    assert isinstance(revision, int) and revision > 1
    etag = f'"{revision}"'
    assert client.delete(path).status_code == 428
    for headers in ([("If-Match", etag), ("If-Match", etag)], [("If-Match", f"W/{etag}")]):
        invalid = client.delete(path, headers=headers)
        assert invalid.status_code == 422
        assert invalid.json()["detail"][0]["loc"] == ["header", "If-Match"]
    response = client.delete(path, headers={"If-Match": f'"{revision - 1}"'})
    assert response.status_code == 412
    assert response.json()["detail"]["code"] == "filesystem_revision_conflict"
    assert client.get(path).json() == published_file


def test_delete_denials_and_missing_nodes_are_indistinguishable(
    filesystem_http: FilesystemHttp, published_file: dict[str, object],
) -> None:
    client = filesystem_http.client
    headers = {"Authorization": "Bearer bob", "If-Match": '"999"'}
    denied = client.delete(f"{BASE}/nodes/{published_file['id']}", headers=headers)
    missing = client.delete(f"{BASE}/nodes/{uuid4()}", headers=headers)
    assert denied.status_code == missing.status_code == 403
    assert denied.json() == missing.json()
    assert denied.headers["cache-control"] == "no-store"


def test_authorization_revoked_after_eligibility_is_checked_again(filesystem_http: FilesystemHttp) -> None:
    from .http_support import create_shared_namespace, replace_shared_access

    client = filesystem_http.client
    namespace = create_shared_namespace(filesystem_http, "read_write")
    node = client.portal.call(publish_file, filesystem_http, namespace.root_node_id, "shared", b"bytes")
    path = f"{BASE}/nodes/{node.id}"
    headers = {"Authorization": "Bearer bob", "If-Match": f'"{node.revision}"'}
    assert client.options(path, headers=headers).status_code == 204
    replace_shared_access(filesystem_http, namespace, "read")
    assert client.delete(path, headers=headers).status_code == 403
    assert client.get(path).json()["name"] == node.name


@pytest.mark.parametrize("root", [False, True])
def test_authorized_directory_and_root_are_not_deletable(filesystem_http: SeededFilesystemHttp, root: bool) -> None:
    client = filesystem_http.client
    root_id = UUID(filesystem_http.home_id)
    node_id = root_id if root else create_directory(filesystem_http, root_id).id
    path = f"{BASE}/nodes/{node_id}"
    options = client.options(path)
    assert options.status_code == 204
    assert set(options.headers["allow"].split(", ")) == {"GET", "OPTIONS", "PATCH"}
    response = client.delete(path, headers={"If-Match": '"999"'})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "filesystem_wrong_node_kind"
    assert client.get(path).status_code == 200


def test_delete_and_options_require_authentication_and_verified_identity(
    filesystem_http: FilesystemHttp, published_file: dict[str, object],
) -> None:
    client = filesystem_http.client
    path = f"{BASE}/nodes/{published_file['id']}"
    for method in ("OPTIONS", "DELETE"):
        response = client.request(method, path, headers={"Authorization": "", "If-Match": '"2"'})
        assert response.status_code == 401
    del filesystem_http.app.dependency_overrides[get_caller_context]
    for method in ("OPTIONS", "DELETE"):
        response = client.request(method, path, headers={"If-Match": '"2"'})
        assert response.status_code == 403


def test_delete_keeps_cookie_csrf_protection(filesystem_http: FilesystemHttp, published_file: dict[str, object]) -> None:
    client = filesystem_http.client
    path = f"{BASE}/nodes/{published_file['id']}"
    headers = {"If-Match": f'"{published_file["revision"]}"', "Cookie": "session=present"}
    assert client.delete(path, headers=headers).status_code == 403
    assert client.get(path).status_code == 200
    allowed = client.delete(path, headers={
        **headers, "Origin": str(filesystem_http.runtime.settings.endpoints.site_base_url).rstrip("/"),
        "X-Umbod-Web-Request": "1",
    })
    assert allowed.status_code == 204


def test_completed_upload_retry_cannot_restore_deleted_file(filesystem_http: SeededFilesystemHttp) -> None:
    client = filesystem_http.client
    root_id = filesystem_http.home_id
    begun = begin_upload(client, f"{BASE}/nodes/{root_id}/uploads", "file.bin", b"x").json()
    assert client.put(begun["transfer"]["url"], content=b"x", headers=begun["transfer"]["headers"]).status_code == 204
    published = client.post(begun["complete_url"])
    assert published.status_code == 201
    node = published.json()
    path = f"{BASE}/nodes/{node['id']}"
    etag = client.get(path).headers["etag"]
    assert client.delete(path, headers={"If-Match": etag}).status_code == 204
    retry = client.post(begun["complete_url"])
    missing = client.get(f"{BASE}/nodes/{uuid4()}")
    assert retry.status_code == missing.status_code == 403
    assert retry.json() == missing.json()
    inspected = client.get(f"{BASE}/uploads/{begun['id']}")
    assert inspected.status_code == 200
    assert inspected.json()["status"] == "completed"
    assert "node" not in inspected.json()


def test_cross_origin_responses_expose_allow_and_etag(
    filesystem_http: FilesystemHttp, published_file: dict[str, object],
) -> None:
    client = filesystem_http.client
    origin = filesystem_http.runtime.settings.cors.origins[0]
    path = f"{BASE}/nodes/{published_file['id']}"
    for method in ("GET", "OPTIONS"):
        response = client.request(method, path, headers={"Origin": origin})
        assert response.status_code in (200, 204)
        assert response.headers["access-control-allow-origin"] == origin
        assert {"allow", "etag"} <= set(response.headers["access-control-expose-headers"].lower().split(", "))
