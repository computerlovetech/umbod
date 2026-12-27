from email.message import Message
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.request import HTTPHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from urllib.response import addinfourl

import pytest

from umbod_sdk.connector_checks.compatibility import ReleaseMetadataError
from umbod_sdk.connector_checks.registry_transport import (
    HttpRegistryTransport,
    RegistryRequest,
    RegistryTransport,
)


class StubOpener:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.requests: list[Request] = []

    def open(self, request: Request, timeout: int) -> BytesIO:
        assert timeout == 15
        self.requests.append(request)
        return BytesIO(self.body)


def test_transport_bounds_response_and_sends_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = StubOpener(b'{"schemaVersion": 2}')
    monkeypatch.setattr("umbod_sdk.connector_checks.registry_transport.build_opener", lambda handler: opener)
    transport: RegistryTransport = HttpRegistryTransport()
    response = transport.get(RegistryRequest(url="https://ghcr.io/v2/image/manifests/1.0.0", token="secret", accept="application/json"))
    assert response.content == opener.body
    assert opener.requests[0].get_header("Authorization") == "Bearer secret"


def test_transport_rejects_oversized_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = StubOpener(b"x" * (4 * 1024 * 1024 + 1))
    monkeypatch.setattr("umbod_sdk.connector_checks.registry_transport.build_opener", lambda handler: opener)
    transport: RegistryTransport = HttpRegistryTransport()
    with pytest.raises(ReleaseMetadataError, match="response size"):
        transport.get(RegistryRequest(url="https://ghcr.io/token", token="", accept="application/json"))


@pytest.mark.parametrize("error", [HTTPError("https://ghcr.io/token?secret", 404, "secret", {}, None), HTTPError("https://ghcr.io", 403, "secret", {}, None), URLError("secret")])
def test_transport_failures_do_not_expose_tokens(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    class FailingOpener:
        def open(self, request: Request, timeout: int) -> BytesIO:
            raise error

    monkeypatch.setattr("umbod_sdk.connector_checks.registry_transport.build_opener", lambda handler: FailingOpener())
    transport: RegistryTransport = HttpRegistryTransport()
    with pytest.raises(ReleaseMetadataError) as captured:
        transport.get(RegistryRequest(url="https://ghcr.io/token", token="secret", accept="application/json"))
    assert "secret" not in str(captured.value)


class RedirectScript(HTTPHandler, HTTPSHandler):
    def __init__(self, status: int, location: str) -> None:
        super().__init__()
        self.status = status
        self.location = location
        self.requests: list[Request] = []

    def https_open(self, request: Request) -> addinfourl:
        self.requests.append(request)
        headers = Message()
        if len(self.requests) == 1:
            headers["Location"] = self.location
            response = addinfourl(BytesIO(), headers, request.full_url, self.status)
            response.msg = "Redirect"
            return response
        response = addinfourl(BytesIO(b"blob"), headers, request.full_url, 200)
        response.msg = "OK"
        return response

    http_open = https_open


def _script_redirect(monkeypatch: pytest.MonkeyPatch, status: int, location: str) -> list[Request]:
    script = RedirectScript(status, location)
    monkeypatch.setattr(
        "umbod_sdk.connector_checks.registry_transport.build_opener",
        lambda handler: build_opener(ProxyHandler({}), handler, script),
    )
    return script.requests


def test_blob_redirect_strips_authorization(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://ghcr.io/v2/image/blobs/sha256:abc"
    location = "https://pkg-containers.githubusercontent.com/blob"
    requests = _script_redirect(monkeypatch, 307, location)
    response = HttpRegistryTransport().get(RegistryRequest(url=url, token="secret", accept="application/json"))
    assert response.content == b"blob"
    assert [request.full_url for request in requests] == [url, location]
    assert requests[0].get_header("Authorization") == "Bearer secret"
    assert requests[1].get_header("Authorization") is None
    assert requests[1].get_header("Accept") == "application/json"


@pytest.mark.parametrize("url", ["http://ghcr.io/blob", "https://untrusted.example/blob", "https://ghcr.io:444/blob", "https://user@ghcr.io/blob"])
def test_unsafe_registry_redirect_is_refused(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _script_redirect(monkeypatch, 302, url)
    original = RegistryRequest(url="https://ghcr.io/token", token="secret", accept="application/json")
    with pytest.raises(ReleaseMetadataError, match="unsupported location"):
        HttpRegistryTransport().get(original)
    assert [request.full_url for request in requests] == [original.url]
    assert requests[0].get_header("Authorization") == "Bearer secret"
