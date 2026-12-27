from collections.abc import Iterator
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from umbod.rest.filesystem import deps

from .http_support import FilesystemHttp
from .test_http_contract import BASE, BODY, creation_payload
from .test_ports_and_dependencies import OPERATIONS, override_filesystem_service


@pytest.fixture
def nonraising_client(filesystem_unseeded_http: FilesystemHttp) -> Iterator[TestClient]:
    client = TestClient(
        filesystem_unseeded_http.root, raise_server_exceptions=False,
        headers={"Authorization": "Bearer alice"},
    )
    try:
        yield client
    finally:
        client.close()


@pytest.mark.parametrize("method,path,operation", OPERATIONS)
@pytest.mark.parametrize("failure", ["service", "serialization"])
def test_unexpected_service_and_response_errors_are_safe_and_no_store(
    filesystem_unseeded_http: FilesystemHttp, nonraising_client: TestClient,
    method: str, path: str, operation: str, failure: str,
) -> None:
    call = getattr(override_filesystem_service(filesystem_unseeded_http, operation), operation)
    if failure == "service":
        call.side_effect = RuntimeError("private storage/key credential")
    else:
        call.return_value = {"credential": "private storage/key"}
    response = nonraising_client.request(
        method, BASE + path.format(id=uuid4()),
        **creation_payload("uploads" if path.endswith("/uploads") else "directories", BODY),
    )
    call.assert_awaited_once()
    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": "internal_server_error", "message": "Request failed."}}


@pytest.mark.parametrize("factory,method,path", [
    ("create_filesystem_browsing", "GET", "/nodes/{id}"),
    ("create_filesystem_explorer", "GET", "/browse"),
    ("create_filesystem_uploads", "POST", "/nodes/{id}/uploads"),
    ("create_filesystem_creation", "POST", "/nodes/{id}/directories"),
])
def test_unexpected_service_factory_errors_are_safe_and_no_store(
    nonraising_client: TestClient,
    monkeypatch: pytest.MonkeyPatch, factory: str, method: str, path: str,
) -> None:
    failing_factory = Mock(side_effect=RuntimeError("private factory credential"))
    monkeypatch.setattr(deps, factory, failing_factory)
    response = nonraising_client.request(
        method, BASE + path.format(id=uuid4()),
        **creation_payload("uploads" if path.endswith("/uploads") else "directories", BODY),
    )
    assert failing_factory.call_count == 1
    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": "internal_server_error", "message": "Request failed."}}


@pytest.mark.parametrize("method,path,operation", OPERATIONS)
def test_unexpected_readiness_errors_are_safe_and_no_store(
    filesystem_unseeded_http: FilesystemHttp, nonraising_client: TestClient,
    monkeypatch: pytest.MonkeyPatch, method: str, path: str, operation: str,
) -> None:
    async def failing_readiness() -> None:
        raise RuntimeError("private database credential")

    monkeypatch.setattr(filesystem_unseeded_http.runtime.persistence_runtime.readiness, "ensure_ready", failing_readiness)
    response = nonraising_client.request(
        method, BASE + path.format(id=uuid4()),
        **creation_payload("uploads" if path.endswith("/uploads") else "directories", BODY),
    )
    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": "internal_server_error", "message": "Request failed."}}
