import json
import logging
from contextlib import AsyncExitStack

import httpx2
import pytest

from tests.umbod.mcp.integration.test_public_app_http_client import _build_public_app
from tests.umbod.mcp.test_http_transport import HEADERS, initialize_session, rpc_result
from umbod.build_identity import UMBOD_RELEASE, UMBOD_REVISION
from umbod.logging import OpenTelemetryJsonFormatter
from umbod.mcp.middleware.response_metadata import RESPONSE_METADATA_KEY


@pytest.mark.asyncio
async def test_public_initialization_and_server_card_share_build_identity() -> None:
    async with AsyncExitStack() as runtime_resources:
        app, token, _context, _publishing_store = await _build_public_app(runtime_resources)
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://localhost") as client:
                card = await client.get("/.well-known/mcp/server-card.json")
                client.headers["Authorization"] = f"Bearer {token}"
                initialized = await initialize_session(client)
                failed = await client.post("/mcp", json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "echo_echo_message", "arguments": {}},
                }, headers=HEADERS)
    assert card.json()["version"] == UMBOD_RELEASE
    assert rpc_result(initialized)["serverInfo"]["version"] == UMBOD_RELEASE
    failure = rpc_result(failed)
    assert failure["isError"]
    assert failure["_meta"][RESPONSE_METADATA_KEY] == {
        "server_version": UMBOD_RELEASE,
        "server_revision": UMBOD_REVISION,
        "request_id": failed.headers["X-Request-ID"],
    }
    assert failed.headers["X-Request-ID"] in failure["content"][-1]["text"]
    for response in (card, initialized, failed):
        assert response.headers["X-Umbod-Version"] == UMBOD_RELEASE
        assert response.headers["X-Umbod-Revision"] == UMBOD_REVISION


@pytest.mark.asyncio
async def test_invocation_log_correlates_with_generated_http_request_id(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="umbod.structured")
    async with AsyncExitStack() as runtime_resources:
        app, token, _context, _publishing_store = await _build_public_app(runtime_resources)
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://localhost") as client:
                client.headers["Authorization"] = f"Bearer {token}"
                await initialize_session(client)
                caplog.clear()
                response = await client.post("/mcp", json={
                    "jsonrpc": "2.0", "id": 71, "method": "tools/call",
                    "params": {
                        "name": "echo_echo_message", "arguments": {"message": "hello"},
                        "_meta": {"traceparent": f"00-{'d' * 32}-{'e' * 16}-01", "tracestate": "vendor=private"},
                    },
                }, headers={
                    **HEADERS, "X-Request-ID": "c" * 32,
                    "traceparent": f"00-{'a' * 32}-{'b' * 16}-01",
                })

    assert not rpc_result(response)["isError"]
    records = [record for record in caplog.records if record.name == "umbod.structured" and record.msg == "mcp tool invocation completed"]
    assert len(records) == 1
    payload = json.loads(OpenTelemetryJsonFormatter("test").format(records[0]))
    request_id = response.headers["X-Request-ID"]
    assert request_id != "c" * 32
    assert payload["attributes"]["event.name"] == "mcp.invocation.completed"
    assert payload["attributes"]["request.id"] == request_id
    assert payload["trace_id"] == "a" * 32
    assert len(payload["span_id"]) == 16
    assert payload["span_id"] != "b" * 16
    audit, = [
        record for record in caplog.records
        if record.name == "umbod.structured" and record.msg == "mcp audit event"
    ]
    activity = json.loads(OpenTelemetryJsonFormatter("test").format(audit))
    assert activity["attributes"]["request.id"] == request_id
    assert activity["trace_id"] == payload["trace_id"]
    assert activity["span_id"] == payload["span_id"]
