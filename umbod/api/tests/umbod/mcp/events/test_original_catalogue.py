import json
from pathlib import Path
from typing import Any

import pytest

from tests.umbod.mcp.test_http_transport import rpc_result

from .wire import CHANNEL, FEED, INBOX, Replica, request


_C15EA2F0_DESCRIPTORS = (
    ("filesystem.file.content_changed", "Subscription", "FileChange"),
    ("filesystem.file.metadata_changed", "Subscription", "FileChange"),
    ("filesystem.directory.child_created", "Subscription", "DirectoryChange"),
    ("filesystem.directory.child_removed", "Subscription", "DirectoryChange"),
    (INBOX, "Inbox", "Message"),
    (CHANNEL, "Channel", "Message"),
    (FEED, "Feed", "Message"),
)


def _historical_events_with_webhooks() -> list[dict[str, Any]]:
    catalogue = json.loads(Path(__file__).with_name("catalogue.json").read_text())
    events = []
    for name, arguments, payload in _C15EA2F0_DESCRIPTORS:
        descriptor = catalogue[name]
        for key, title in (("inputSchema", arguments), ("payloadSchema", payload)):
            schema = descriptor[key]
            schema["title"] = title
            for field, properties in schema["properties"].items():
                properties["title"] = field.replace("_", " ").title()
        events.append({"name": name, "delivery": ["poll", "webhook"], **descriptor})
    return events


@pytest.mark.asyncio
async def test_indirect_paths_and_obsolete_query_do_not_select_historical_catalogue(replica: Replica) -> None:
    async with replica() as client:
        native = rpc_result(await request(client, "events/list", {}))["events"]
        assert "title" not in native[0]["inputSchema"]
        for path, product in (("/%6dcp", "ChatGPT/1"), ("/mcp?event_discovery=original", "other")):
            response = await request(client, "events/list", {}, path=path, **{"user-agent": product})
            assert rpc_result(response)["events"] == native


@pytest.mark.asyncio
@pytest.mark.parametrize(("product", "params"), [("ChatGPT/1", {}), ("openai-mcp/1", {"cursor": None})])
async def test_original_catalogue_matches_historical_result_except_webhook_delivery(
    replica: Replica, product: str, params: dict[str, object],
) -> None:
    async with replica() as client:
        response = await request(client, "events/list", params, **{"user-agent": product})
    result = rpc_result(response)
    result.pop("_meta", None)
    assert result == {"resultType": "complete", "events": _historical_events_with_webhooks()}
