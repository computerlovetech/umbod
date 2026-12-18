import json
from hashlib import sha256

import pytest
from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive, Scope, Send

from umbod.hosting.mcp_logging import configure_mcp_logging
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


async def test_disconnect_after_complete_body_is_not_an_upload_failure() -> None:
    published: list[BodyDisconnect] = []
    disconnects = create_disconnect_signal(create_application_failure_signal())
    disconnects.connect("test.capture", published.append)
    messages: list[Message] = [{"type": "http.request"}, {"type": "http.disconnect"}]

    async def receive() -> Message:
        return messages.pop(0)

    async def send(message: Message) -> None:
        pytest.fail("No response expected")

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        assert await receive() == {"type": "http.request"}
        assert await receive() == {"type": "http.disconnect"}
        raise ClientDisconnect

    with pytest.raises(ClientDisconnect):
        await ObserveBodyDisconnect(application, disconnects)({"method": "POST"}, receive, send)
    assert not published
