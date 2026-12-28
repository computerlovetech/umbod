import subprocess
import sys

import pytest
from pydantic import ValidationError

from umbod.core.filesystem.events.declarations import FILESYSTEM_EVENTS, NodeArguments
from umbod.core.filesystem.events.models import ChangeKind
from umbod.core.messaging.routed_declarations import (
    ROUTED_EVENTS,
    ChannelArguments,
    FeedArguments,
    InboxArguments,
)
from umbod.core.messaging.routed_provider import RoutedKind
from umbod.proxies import Model


def test_public_declarations_load_without_mcp_dependencies() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from umbod.core.filesystem.events.declarations import FILESYSTEM_EVENTS\n"
            "from umbod.core.messaging.routed_declarations import ROUTED_EVENTS\n"
            "from umbod.core.messaging.event_reader import JournalReader\n"
            "assert not any(name.startswith(('umbod.mcp', 'fastmcp', 'mcp')) for name in sys.modules)",
        ],
        check=True,
    )


def test_every_public_kind_has_one_transport_independent_contract() -> None:
    assert [event.name for event in FILESYSTEM_EVENTS] == [kind.value for kind in ChangeKind]
    assert [event.name for event in ROUTED_EVENTS] == [kind.value for kind in RoutedKind]
    for event in (*FILESYSTEM_EVENTS, *ROUTED_EVENTS):
        assert event.description.strip()
        assert not hasattr(event.payload, "for_subscription")
        assert not hasattr(event.arguments, "for_subscription")


@pytest.mark.parametrize(
    ("arguments", "raw"),
    [
        (NodeArguments, {}),
        (NodeArguments, {"node_id": "bad"}),
        (NodeArguments, {"node_id": "00000000-0000-0000-0000-000000000001", "extra": 1}),
        (InboxArguments, {"viewer": "someone"}),
        (ChannelArguments, {}),
        (ChannelArguments, {"channel_id": " "}),
        (ChannelArguments, {"channel_id": "team", "publisher_id": "user"}),
        (FeedArguments, {}),
        (FeedArguments, {"publisher_id": "x" * 201}),
        (FeedArguments, {"publisher_id": "user", "channel_id": "team"}),
    ],
)
def test_invalid_subscription_arguments_are_rejected(arguments: type[Model], raw: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        arguments.model_validate(raw)
