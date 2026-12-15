import pytest

from messaging.ports import EventStream
from tests.support.messaging import InMemoryEventStreamFactory
from umbod.core.activation.events import connector_capability_activation_changed_event


def make_tool_change_stream() -> EventStream:
    return InMemoryEventStreamFactory("Connector tool change event stream is closed").create()


@pytest.mark.asyncio
async def test_api_publishes_metadata_only_tool_changed_event() -> None:
    stream = make_tool_change_stream()
    event = await stream.append(
        connector_capability_activation_changed_event("native", "test", "tool", "echo")
    )

    assert event.sequence == 1
    assert event.event.metadata == {
        "connector_kind": "native", "connector_id": "test",
        "capability_kind": "tool", "capability_key": "echo",
    }
