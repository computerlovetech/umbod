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
@pytest.mark.parametrize("params", [{}, {"cursor": None}], ids=["absent", "null"])
async def test_original_catalogue_matches_historical_result_except_webhook_delivery(
    replica: Replica, params: dict[str, object],
) -> None:
    async with replica() as client:
        response = await request(client, "events/list", params, path="/mcp?event_discovery=original")
    result = rpc_result(response)
    result.pop("_meta", None)
    assert result == {"resultType": "complete", "events": _historical_events_with_webhooks()}
