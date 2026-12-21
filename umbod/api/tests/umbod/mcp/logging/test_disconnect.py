import json
from asyncio import CancelledError
from collections.abc import Awaitable, Callable
from hashlib import sha256
from typing import Never

import pytest
from anyio import ClosedResourceError, WouldBlock
from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive, Scope, Send

from umbod.hosting.mcp_logging import configure_mcp_logging
from umbod.http_metadata import HttpMetadataMiddleware
from umbod.logging import configure_server_logging, create_application_failure_signal
from umbod.mcp.http_transport import create_observed_mcp_http_app
from umbod.mcp.logging.disconnect import BodyDisconnect, ObserveBodyDisconnect, create_disconnect_signal

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_logging")]


@pytest.mark.parametrize("modern", [False, True])
@pytest.mark.parametrize("partial", [False, True])
async def test_interrupted_mcp_post_logs_one_correlated_warning(
    modern: bool, partial: bool, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    auth = StaticTokenVerifier(tokens={"private-token": {"client_id": "private-client", "scopes": []}})
    disconnects = create_disconnect_signal(create_application_failure_signal())
    published: list[BodyDisconnect] = []
    disconnects.connect("test.capture", published.append)
    app = create_observed_mcp_http_app(FastMCP(auth=auth), path="/mcp", max_request_body_bytes=4096, disconnects=disconnects)
    headers = [
        (b"host", b"localhost"), (b"accept", b"application/json, text/event-stream"),
        (b"content-type", b"application/json"), (b"authorization", b"Bearer private-token"),
        (b"content-length", b"100"), (b"user-agent", b"private-user-agent"),
    ]
    if modern:
        headers.extend([(b"mcp-protocol-version", b"private-version"), (b"mcp-session-id", b"ab12" * 8)])
    scope: Scope = {
        "type": "http", "method": "POST", "path": "/mcp", "headers": headers,
        "query_string": b"private-query", "scheme": "http", "http_version": "1.1",
    }
    messages: list[Message] = [{"type": "http.disconnect"}]
    if partial:
        messages.insert(0, {"type": "http.request", "body": b"private-body", "more_body": True})
    sent: list[Message] = []

    async def receive() -> Message:
        return messages.pop(0)

    async def send(message: Message) -> None:
        sent.append(message)

    async with app.router.lifespan_context(app):
        await app(scope, receive, send)
    output = capsys.readouterr().out
    assert "private-" not in output + repr(published)
    assert "ab12" * 8 not in output + repr(published)
    records = [json.loads(line) for line in output.splitlines()]
    warning, = [record for record in records if record["severity_text"] in ("WARNING", "ERROR")]
    assert warning["severity_text"] == "WARNING"
    attributes = warning["attributes"]
    assert attributes["event.name"] == "mcp.transport.client_disconnected"
    assert len(attributes["request.id"]) == 32
    assert attributes["http.request.body.received_bytes"] == (12 if partial else 0)
    assert attributes["http.request.content_length"] == 100
    assert attributes["mcp.protocol.version"] == ("unknown" if modern else "absent")
    assert attributes["http.server.duration_ms"] >= 0
    event, = published
    assert event.request_id == attributes["request.id"]
    assert attributes["mcp.client.id_hash"] == event.client_hash
    assert len(event.client_hash) == 64
    assert event.client_hash != sha256(b"private-client").hexdigest()
    if modern:
        assert attributes["mcp.session.id_hash"] == sha256(b"ab12" * 8).hexdigest()
        assert not sent
    else:
        assert dict(sent[0]["headers"])[b"x-request-id"].decode() == attributes["request.id"]


type Request = Callable[[str, list[Message], tuple[BaseException, ...]], Awaitable[None]]


def _raise_chain(first: BaseException, *remaining: BaseException) -> Never:
    if not remaining:
        if first.__suppress_context__ and first.__cause__ is None:
            raise first from None
        raise first
    try:
        raise first
    except Exception:
        _raise_chain(*remaining)


def _observer(published: list[BodyDisconnect]) -> Request:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    disconnects = create_disconnect_signal(create_application_failure_signal())
    disconnects.connect("test.capture", published.append)

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        for _ in range(scope["message_count"]):
            await receive()
        _raise_chain(*scope["chain"])

    async def send(message: Message) -> None:
        pytest.fail("No response expected")

    app = HttpMetadataMiddleware(ObserveBodyDisconnect(application, disconnects))

    async def request(method: str, messages: list[Message], chain: tuple[BaseException, ...]) -> None:
        async def receive() -> Message:
            return messages.pop(0)

        scope: Scope = {"type": "http", "method": method, "headers": [], "message_count": len(messages), "chain": chain}
        await app(scope, receive, send)

    return request


def _from(error: Exception, cause: Exception | None) -> Exception:
    error.__cause__ = cause
    return error


@pytest.mark.parametrize("chain", [
    (ClientDisconnect(), ClosedResourceError("private-error")),
    (ClientDisconnect(), WouldBlock(), ClosedResourceError("private-error")),
    pytest.param(
        (ClientDisconnect(), WouldBlock(), _from(ClosedResourceError("private-error"), None)),
        id="anyio-blocked-writer-closed",
    ),
    (RuntimeError(), _from(ClosedResourceError(), ClientDisconnect())),
])
async def test_forwarding_failure_after_interruption_only_warns_once(
    chain: tuple[BaseException, ...], capsys: pytest.CaptureFixture[str],
) -> None:
    published: list[BodyDisconnect] = []
    request = _observer(published)
    messages: list[Message] = [{"type": "http.disconnect"}]
    partial = len(chain) == 3
    if partial:
        messages.insert(0, {"type": "http.request", "body": b"private-body", "more_body": True})
    await request("POST", messages, chain)

    output = capsys.readouterr().out
    assert "private-" not in output + repr(published)
    event, = published
    records = [json.loads(line) for line in output.splitlines()]
    warning, = [record for record in records if record["severity_text"] in ("WARNING", "ERROR")]
    assert warning["severity_text"] == "WARNING"
    attributes = warning["attributes"]
    assert attributes["event.name"] == "mcp.transport.client_disconnected"
    assert attributes["request.id"] == event.request_id
    assert attributes["http.request.body.received_bytes"] == event.received_bytes == (12 if partial else 0)


@pytest.mark.parametrize("method, messages", [
    ("GET", [{"type": "http.disconnect"}]),
    ("POST", []),
    ("POST", [{"type": "http.request"}, {"type": "http.disconnect"}]),
    ("POST", [{"type": "http.request", "more_body": False}, {"type": "http.disconnect"}]),
])
@pytest.mark.parametrize("wrapped", [False, True])
async def test_without_interruption_the_original_failure_escapes(
    method: str, messages: list[Message], wrapped: bool, capsys: pytest.CaptureFixture[str],
) -> None:
    published: list[BodyDisconnect] = []
    request = _observer(published)
    chain = (ClientDisconnect(), ClosedResourceError()) if wrapped else (ClientDisconnect(),)
    with pytest.raises(type(chain[-1])) as caught:
        await request(method, messages.copy(), chain)
    assert caught.value is chain[-1]
    assert not published
    assert not capsys.readouterr().out


@pytest.mark.parametrize("chain", [
    (ClosedResourceError(),),
    (WouldBlock(), ClosedResourceError()),
    (ClientDisconnect(), RuntimeError(), ClosedResourceError()),
    (ClientDisconnect(), WouldBlock(), WouldBlock(), ClosedResourceError()),
    (ClientDisconnect(), _from(ClosedResourceError(), None)),
    (ClientDisconnect(), _from(WouldBlock(), None), ClosedResourceError()),
    (ClientDisconnect(), _from(ClosedResourceError(), RuntimeError())),
    (ClientDisconnect(), _from(WouldBlock(), RuntimeError()), ClosedResourceError()),
    (ClientDisconnect(), WouldBlock(), _from(ClosedResourceError(), RuntimeError())),
    (RuntimeError(), WouldBlock(), _from(ClosedResourceError(), None)),
    (RuntimeError(),),
    (CancelledError(),),
])
async def test_interruption_does_not_hide_other_failures(
    chain: tuple[BaseException, ...], capsys: pytest.CaptureFixture[str],
) -> None:
    published: list[BodyDisconnect] = []
    request = _observer(published)
    with pytest.raises(type(chain[-1])) as caught:
        await request("POST", [{"type": "http.disconnect"}], chain)
    assert caught.value is chain[-1]
    assert len(published) == 1
    assert capsys.readouterr().out.count("mcp.transport.client_disconnected") == 1


async def test_interruption_does_not_hide_a_later_requests_forwarding_failure() -> None:
    published: list[BodyDisconnect] = []
    request = _observer(published)
    await request("POST", [{"type": "http.disconnect"}], (ClientDisconnect(),))
    failure = ClosedResourceError()
    with pytest.raises(ClosedResourceError) as caught:
        await request("POST", [], (ClientDisconnect(), failure))
    assert caught.value is failure
    assert len(published) == 1
