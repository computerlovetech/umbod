import asyncio
import json
from typing import Any

import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.utilities.pagination import CursorState

from tests.umbod.mcp.sdk_draft_support import PROXY_PATH, draft_harness
from tests.umbod.mcp.test_http_transport import HEADERS, rpc_result
from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.hosting.logging.mcp import configure_mcp_logging
from umbod.infrastructure import create_routed_events_compatibility
from umbod.logging import configure_server_logging, create_application_failure_signal
from umbod.mcp.http_transport import create_mcp_http_app, eligible_event_request
from umbod.mcp.logging.protocol import create_protocol_signal

from .webhook_receiver import Receiver
from .wire import MODERN, VERSIONS, Replica, WebhookReplica, create_webhook_replica, discover, event_rpc, request

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_logging")]


def _completions(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    records = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    completions = [
        record for record in records
        if record.get("attributes", {}).get("event.name") == "mcp.protocol.completed"
    ]
    assert all(record["severity_text"] == "INFO" for record in completions)
    return [record["attributes"] for record in completions]


def _assert_selection(record: dict[str, Any], family: str, adapter: str, source: str) -> None:
    assert record["mcp.client.family"] == family
    assert record["mcp.events.adapter"] == adapter
    assert record["mcp.events.selection_source"] == source
    if adapter == "original":
        assert record["mcp.events.original_discovery"] is True
    else:
        assert "mcp.events.original_discovery" not in record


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
            ("/mcp", "public", "ChatGPT/1", "chatgpt", "original", "family"),
            (PROXY_PATH, "proxy", "openai-mcp/1.0.0 (Codex)", "openai_mcp", "native", "default"),
            (PROXY_PATH, "proxy", "ChatGPT/1", "chatgpt", "native", "default"),
            ("/mcp", "public", "Other", "unknown", "native", "default"),
        ]
        responses = await asyncio.gather(*(
            request(client, "tools/list", {}, path=path, **{"user-agent": agent}) for path, _, agent, *_ in scans
        ))
        rejected = await request(client, "tools/list", {}, path="/mcp/proxies/not-published")
        assert rejected.status_code == 404
        records = _completions(capsys)
        assert len(records) == len(scans)
        for response, (_, route, _, family, adapter, source) in zip(responses, scans, strict=True):
            tools = rpc_result(response)["tools"]
            record, = [item for item in records if item["request.id"] == response.headers["x-request-id"]]
            assert record["mcp.route"] == route
            _assert_selection(record, family, adapter, source)
            assert record["mcp.protocol.version"] == MODERN
            assert record["mcp.method"] == "tools/list"
            assert record["mcp.tools.count"] == len(tools)


async def test_query_strings_do_not_override_or_leak_into_remapped_discovery(
    event_settings: AppConfig, persistence: PersistenceRuntime, receiver: Receiver, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    paths = ("/mcp", "/mcp?event_discovery=original", "/mcp?extra=private-query")
    remapped = create_routed_events_compatibility((("claude", "openai"),), eligible_event_request)
    async with create_webhook_replica(
        event_settings, persistence, receiver.ssl_context, compatibility=remapped,
    ) as (client, _):
        client.headers["user-agent"] = "Claude-Desktop/private-version"
        responses = await asyncio.gather(*(request(client, "server/discover", {}, path=path) for path in paths))
    for response in responses:
        capabilities = rpc_result(response)["capabilities"]
        assert capabilities["events"] == {}
        assert capabilities["extensions"]["io.modelcontextprotocol/events"] == {}
    records = _completions(capsys)
    assert len(records) == len(paths)
    for record in records:
        assert record["mcp.events.advertised"] is True
        _assert_selection(record, "claude", "openai", "family")
        assert "private-version" not in str(record)
        assert "event_discovery" not in str(record) and "private-query" not in str(record)


async def test_native_cursor_only_fails_on_selected_request_and_error_is_marked(
    replica: Replica, event_settings: AppConfig, persistence: PersistenceRuntime, receiver: Receiver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    params = {"cursor": CursorState(offset=2).encode()}
    empty = create_routed_events_compatibility((), eligible_event_request)
    async with (
        replica() as client,
        create_webhook_replica(event_settings, persistence, receiver.ssl_context, compatibility=empty) as (other, _),
    ):
        client.headers["user-agent"] = other.headers["user-agent"] = "openai-mcp/private-version"
        automatic, accepted = await asyncio.gather(
            request(client, "events/list", params),
            request(other, "events/list", params, authorization="Bearer outsider"),
        )
        restored = await request(other, "events/list", params)
    assert automatic.json()["error"]["code"] == -32602
    assert rpc_result(accepted)["events"] == rpc_result(restored)["events"]
    records = _completions(capsys)
    assert sorted(record["mcp.outcome"] for record in records) == ["rpc_error", "success", "success"]
    for record in records:
        if record["mcp.outcome"] == "rpc_error":
            _assert_selection(record, "openai_mcp", "original", "family")
            assert record["mcp.rpc.error_code"] == -32602
        else:
            _assert_selection(record, "openai_mcp", "native", "default")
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
        assert rpc_result(await request(http, "tools/list", {}))["tools"]
    assert _completions(capsys) == []


@pytest.mark.parametrize(("version", "agent", "family", "adapter", "source"), [
    *((version, "ChatGPT/1", "chatgpt", "openai", "legacy") for version in VERSIONS if version != MODERN),
    (MODERN, "ChatGPT/1", "chatgpt", "original", "family"),
    (MODERN, "Other", "unknown", "native", "default"),
])
async def test_discovery_and_catalogue_logs_match_wire_capabilities_and_delivery(
    replica: Replica, version: str, agent: str, family: str, adapter: str, source: str, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    async with replica() as client:
        client.headers["user-agent"] = agent
        capabilities = (await discover(client, version))["capabilities"]
        events = (await event_rpc(client, "events/list"))["result"]["events"]
    handshake, listing = _completions(capsys)
    assert handshake["mcp.method"] == ("server/discover" if version == MODERN else "initialize")
    assert handshake["mcp.protocol.version"] == listing["mcp.protocol.version"] == version
    for record in (handshake, listing):
        _assert_selection(record, family, adapter, source)
    assert handshake["mcp.events.advertised"] is ("events" in capabilities) is (version != MODERN)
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
        client.headers["user-agent"] = "ChatGPT/private-version"
        assert "events" not in (await discover(client, MODERN))["capabilities"]
        baseline = await event_rpc(client, "events/list")
        client.headers["user-agent"] = "openai-mcp/1"
        assert (await request(client, "events/list", {})).json() == baseline
    handshake, *listings = _completions(capsys)
    assert len(listings) == 2
    _assert_selection(handshake, "chatgpt", "native", "static")
    _assert_selection(listings[0], "chatgpt", "native", "static")
    _assert_selection(listings[1], "openai_mcp", "native", "static")
    assert handshake["mcp.events.advertised"] is False
    assert handshake["mcp.events.extension"] is True


async def test_concurrent_verification_errors_match_each_adapter_without_webhook_details(
    manual_replica: WebhookReplica, receiver: Receiver, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    receiver.status = 202
    async with manual_replica() as (original, _), manual_replica() as (native, _):
        original.headers["user-agent"] = "ChatGPT/private-version"
        native.headers["user-agent"] = "Claude/private-version"
        historical, standard = await asyncio.gather(receiver.subscribe(original), receiver.subscribe(native))
    assert historical["error"]["code"] == -32015
    assert standard["error"]["code"] == -32027
    records = _completions(capsys)
    assert len(records) == 2
    by_code = {record["mcp.rpc.error_code"]: record for record in records}
    _assert_selection(by_code[historical["error"]["code"]], "chatgpt", "original", "family")
    _assert_selection(by_code[standard["error"]["code"]], "claude", "native", "default")
    for record in records:
        assert record["mcp.method"] == "events/subscribe"
        assert record["mcp.outcome"] == "rpc_error"
        assert all(value not in str(record) for value in (receiver.url, receiver.secret, "private-version", "Bearer"))


async def test_webhook_registration_renewal_and_cancellation_log_each_dispatch_including_denial(
    manual_replica: WebhookReplica, receiver: Receiver, capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    async with manual_replica() as (client, _):
        client.headers["user-agent"] = "ChatGPT/private-version"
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
    for record in records:
        _assert_selection(record, "chatgpt", "original", "family")
        assert all(value not in str(record) for value in (subscription["id"], receiver.url, receiver.secret))
