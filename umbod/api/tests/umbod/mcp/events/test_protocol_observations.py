import asyncio
import json
from typing import Any

import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.utilities.pagination import CursorState

from tests.umbod.mcp.sdk_draft_support import PROXY_PATH, draft_harness
from tests.umbod.mcp.test_http_transport import HEADERS, rpc_result
from umbod.hosting.logging.mcp import configure_mcp_logging
from umbod.logging import configure_server_logging, create_application_failure_signal
from umbod.mcp.http_transport import create_mcp_http_app
from umbod.mcp.logging.protocol import create_protocol_signal

from .webhook_receiver import Receiver
from .wire import MODERN, ORIGINAL, VERSIONS, Replica, WebhookReplica, discover, event_rpc, request

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_logging")]


def _completions(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    records = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    completions = [
        record for record in records
        if record.get("attributes", {}).get("event.name") == "mcp.protocol.completed"
    ]
    assert all(record["severity_text"] == "INFO" for record in completions)
    return [record["attributes"] for record in completions]


async def test_public_app_logs_each_tool_scan_with_original_route_and_request_id(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    async with (
        draft_harness(monkeypatch, surface="proxy") as harness,
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(harness.app), base_url="http://localhost",
            headers={**HEADERS, "authorization": "Bearer admin"},
        ) as client,
    ):
        scans = [
            ("/mcp", "public", "ChatGPT/1", "chatgpt"),
            (PROXY_PATH, "proxy", "openai-mcp/1.0.0 (Codex)", "openai_mcp"),
            (PROXY_PATH + "?event_discovery=original", "proxy", "Other", "unknown"),
            (ORIGINAL, "public", "Other", "unknown"),
            ("/mcp", "public", "Other", "unknown"),
        ]
        responses = await asyncio.gather(*(
            request(client, "tools/list", {}, path=path, **{"user-agent": agent}) for path, _, agent, _ in scans
        ))
        rejected = await request(client, "tools/list", {}, path="/mcp/proxies/not-published")
        assert rejected.status_code == 404
        records = _completions(capsys)
        assert len(records) == len(scans)
        for response, (path, route, _, family) in zip(responses, scans, strict=True):
            tools = rpc_result(response)["tools"]
            record, = [item for item in records if item["request.id"] == response.headers["x-request-id"]]
            assert record["mcp.route"] == route
            assert record.get("mcp.events.original_discovery", False) is (path == ORIGINAL)
            assert record["mcp.client.family"] == family
            assert record["mcp.protocol.version"] == MODERN
            assert record["mcp.method"] == "tools/list"
            assert record["mcp.tools.count"] == len(tools)


async def test_only_exact_original_query_omits_alias_and_marks_discovery(
    replica: Replica, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    controls = (
        "/mcp", "/mcp?event_discovery=Original", f"{ORIGINAL}&event_discovery=original",
        f"{ORIGINAL}&extra=private-query",
    )
    async with replica() as client:
        selected, *ordinary = await asyncio.gather(*(
            request(client, "server/discover", {}, path=path) for path in (ORIGINAL, *controls)
        ))
        restored = await request(client, "server/discover", {})
    control = rpc_result(restored)
    assert all(rpc_result(response) == control for response in ordinary)
    assert control["capabilities"].pop("events") == {}
    assert control["capabilities"]["extensions"]["io.modelcontextprotocol/events"] == {}
    assert rpc_result(selected) == control
    records = _completions(capsys)
    assert len(records) == len(controls) + 2
    assert sum(not record["mcp.events.advertised"] for record in records) == 1
    for record in records:
        assert record.get("mcp.events.original_discovery", False) is (not record["mcp.events.advertised"])
        assert "event_discovery" not in str(record) and "private-query" not in str(record)


async def test_native_cursor_only_fails_on_selected_request_and_error_is_marked(
    replica: Replica, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    params = {"cursor": CursorState(offset=2).encode()}
    async with replica() as client, replica() as other:
        rejected, accepted = await asyncio.gather(
            request(client, "events/list", params, path=ORIGINAL),
            request(other, "events/list", params, authorization="Bearer outsider"),
        )
        restored = await request(client, "events/list", params)
    assert rejected.json()["error"]["code"] == -32602
    assert rpc_result(accepted)["events"] == rpc_result(restored)["events"]
    records = _completions(capsys)
    assert sorted(record["mcp.outcome"] for record in records) == ["rpc_error", "success", "success"]
    for record in records:
        assert record.get("mcp.events.original_discovery", False) is (record["mcp.outcome"] == "rpc_error")
        assert params["cursor"] not in str(record) and "event_discovery" not in str(record)


async def test_observer_only_logs_its_own_http_app_across_lifespans(capsys: pytest.CaptureFixture[str]) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    server = FastMCP()
    observed = create_mcp_http_app(
        server, path="/mcp", max_request_body_bytes=4096,
        protocol_observations=create_protocol_signal(create_application_failure_signal()),
    )
    other = create_mcp_http_app(server, path="/mcp", max_request_body_bytes=4096)
    async with other.lifespan(other):
        for _ in range(2):
            async with observed.lifespan(observed):
                for app in (observed, other):
                    async with httpx2.AsyncClient(
                        transport=httpx2.ASGITransport(app), base_url="http://localhost", headers=HEADERS,
                    ) as client:
                        assert rpc_result(await request(client, "tools/list", {}))["tools"] == []
                    assert len(_completions(capsys)) == int(app is observed)


async def test_administrator_scan_does_not_log_protocol_completions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    async with (
        draft_harness(monkeypatch) as harness,
        harness.connect("admin") as client,
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(harness.app), base_url="http://localhost",
            headers={**HEADERS, "authorization": "Bearer admin"},
        ) as http,
    ):
        assert await client.list_tools()
        assert rpc_result(await request(http, "tools/list", {}, path=ORIGINAL))["tools"]
    assert _completions(capsys) == []


@pytest.mark.parametrize(("version", "path"), [
    *((version, "/mcp") for version in VERSIONS), ("2025-11-25", ORIGINAL), (MODERN, ORIGINAL),
])
async def test_discovery_and_catalogue_logs_match_wire_capabilities_and_delivery(
    replica: Replica, version: str, path: str, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    async with replica() as client:
        client.params = httpx2.URL(path).params
        capabilities = (await discover(client, version))["capabilities"]
        events = (await event_rpc(client, "events/list"))["result"]["events"]
    handshake, listing = _completions(capsys)
    assert handshake["mcp.method"] == ("server/discover" if version == MODERN else "initialize")
    assert handshake["mcp.protocol.version"] == listing["mcp.protocol.version"] == version
    selected = path == ORIGINAL and version == MODERN
    for record in (handshake, listing):
        assert record.get("mcp.events.original_discovery", False) is selected
    assert handshake["mcp.events.advertised"] is (not selected)
    assert ("events" in capabilities) is (not selected)
    assert handshake["mcp.tools.advertised"] is True and "tools" in capabilities
    assert handshake["mcp.events.extension"] is (version == MODERN)
    assert listing["mcp.method"] == "events/list"
    assert listing["mcp.events.count"] == len(events) == 7
    assert listing["mcp.events.webhook_count"] == 7


async def test_native_discovery_logs_extension_without_compatibility_alias(
    native_replica: WebhookReplica, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    async with native_replica() as (client, _):
        assert "events" not in (await discover(client, MODERN))["capabilities"]
        baseline = await event_rpc(client, "events/list")
        assert (await request(client, "events/list", {}, path=ORIGINAL)).json() == baseline
    handshake, *listings = _completions(capsys)
    assert len(listings) == 2
    assert all(not record.get("mcp.events.original_discovery") for record in listings)
    assert handshake["mcp.events.advertised"] is False
    assert handshake["mcp.events.extension"] is True


async def test_webhook_registration_renewal_and_cancellation_log_each_dispatch_including_denial(
    manual_replica: WebhookReplica, receiver: Receiver, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    async with manual_replica() as (client, _):
        subscription = (await receiver.subscribe(client))["result"]
        assert (await receiver.subscribe(client))["result"]["id"] == subscription["id"]
        assert (await receiver.cancel(client, "outsider"))["error"]["code"] == -32023
        assert (await receiver.cancel(client))["result"]["resultType"] == "complete"
    records = _completions(capsys)
    assert [(record["mcp.method"], record["mcp.outcome"]) for record in records] == [
        ("events/subscribe", "success"),
        ("events/subscribe", "success"),
        ("events/unsubscribe", "rpc_error"),
        ("events/unsubscribe", "success"),
    ]
    assert records[2]["mcp.rpc.error_code"] == -32023
