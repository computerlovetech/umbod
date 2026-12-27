from uuid import uuid4

import pytest

from umbod.core.persistence import Database
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.filesystem.deps import get_filesystem_database

from .http_support import FilesystemHttp, SeededFilesystemHttp
from .test_content import upload_file
from .test_http_contract import BASE, BODY


@pytest.fixture
def upload_parent(filesystem_http: SeededFilesystemHttp) -> str:
    client = filesystem_http.client
    root_id = filesystem_http.home_id
    response = client.post(f"{BASE}/nodes/{root_id}/directories", json=BODY)
    assert response.status_code == 201
    return response.json()["id"]


def upload_path(parent_id: str) -> str:
    return f"{BASE}/nodes/{parent_id}/uploads"


def test_upload_options_rejects_without_resolving_storage(filesystem_http: FilesystemHttp) -> None:
    def forbid_database() -> Database:
        pytest.fail("Upload OPTIONS must not resolve filesystem storage")

    filesystem_http.app.dependency_overrides[get_filesystem_database] = forbid_database
    client = filesystem_http.client
    options = client.options(upload_path(str(uuid4())))
    assert options.status_code == 405
    assert options.headers["allow"] == "POST"
    assert options.headers["cache-control"] == "no-store"


def test_upload_cors_preflight_is_not_an_authorized_options_handler(filesystem_http: FilesystemHttp) -> None:
    origin = filesystem_http.runtime.settings.cors.origins[0]
    response = filesystem_http.client.options(upload_path(str(uuid4())), headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] in (origin, "*")
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "allow" not in response.headers


def test_readable_directory_does_not_imply_upload_authority(
    filesystem_http: FilesystemHttp,
) -> None:
    from .http_support import create_shared_namespace

    client = filesystem_http.client
    namespace = create_shared_namespace(filesystem_http, "read")
    upload_parent = str(namespace.root_node_id)
    bob = {"Authorization": "Bearer bob"}
    assert client.get(f"{BASE}/nodes/{upload_parent}", headers=bob).status_code == 200
    response = client.post(upload_path(upload_parent), json={**BODY, "size_bytes": 0}, headers=bob)
    missing = client.post(upload_path(str(uuid4())), json={**BODY, "size_bytes": 0}, headers=bob)
    assert response.status_code == missing.status_code == 403
    assert response.json() == missing.json()
    assert response.json()["detail"]["code"] == "filesystem_permission_denied"


def test_private_and_missing_upload_parents_are_indistinguishable(
    filesystem_http: FilesystemHttp, upload_parent: str,
) -> None:
    client = filesystem_http.client
    bob = {"Authorization": "Bearer bob"}
    private = client.post(upload_path(upload_parent), json={**BODY, "size_bytes": 0}, headers=bob)
    missing = client.post(upload_path(str(uuid4())), json={**BODY, "size_bytes": 0}, headers=bob)
    assert private.status_code == missing.status_code == 403
    assert private.json() == missing.json()
    assert private.json()["detail"]["code"] == "filesystem_permission_denied"


def test_file_upload_parent_returns_wrong_node_kind(
    filesystem_http: FilesystemHttp, upload_parent: str,
) -> None:
    uploaded = upload_file(filesystem_http.client, upload_path(upload_parent), "file.bin", b"payload")
    assert uploaded.status_code == 201
    response = filesystem_http.client.post(upload_path(uploaded.json()["id"]), json={**BODY, "size_bytes": 0})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "filesystem_wrong_node_kind"


def test_unverified_upload_begin_matches_missing_denial(
    filesystem_http: FilesystemHttp, upload_parent: str,
) -> None:
    client = filesystem_http.client
    missing = client.post(upload_path(str(uuid4())), json={**BODY, "size_bytes": 0})
    del filesystem_http.app.dependency_overrides[get_caller_context]
    response = client.post(upload_path(upload_parent), json={**BODY, "size_bytes": 0})
    assert response.status_code == missing.status_code == 403
    assert response.json() == missing.json()


def test_anonymous_upload_begin_requires_authentication(filesystem_http: FilesystemHttp) -> None:
    response = filesystem_http.client.post(
        upload_path(str(uuid4())), json={**BODY, "size_bytes": 0}, headers={"Authorization": ""},
    )
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
