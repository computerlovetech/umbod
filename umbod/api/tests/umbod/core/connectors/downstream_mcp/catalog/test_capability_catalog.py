from datetime import UTC, datetime

import pytest

from umbod.core.connectors.downstream_mcp.catalog.capability_catalog import normalize_catalog
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredServerIcon, DiscoveredToolWithoutOutputSchema, NoAuthConnectorDefinition, ToolCatalogSnapshot, ToolIdentity,
)


@pytest.mark.parametrize(("first", "expected"), [
    ("", ""),
    ("https://icons.example.test/logo.png", "https://icons.example.test/logo.png"),
    ("data:image/png;base64,aWNvbg==", "data:image/png;base64,aWNvbg=="),
    ("https://user:secret@icons.example.test/logo.png", ""),
    ("file:///tmp/logo.png", ""),
])
def test_normalized_capability_uses_only_a_safe_first_server_icon(first: str, expected: str) -> None:
    definition = NoAuthConnectorDefinition(
        connector_id="alpha", display_name="Alpha", endpoint_url="https://alpha.example/mcp",
    )
    icons = (DiscoveredServerIcon(src=first), DiscoveredServerIcon(src="https://icons.example.test/other.png")) if first else ()
    snapshot = ToolCatalogSnapshot(
        connector_id="alpha", discovered_at=datetime.now(UTC), server_icons=icons,
        tools=(DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id="alpha", downstream_name="echo"), title="Echo",
            description="Echo", input_schema={"type": "object"},
        ),),
    )
    record, = normalize_catalog(definition, snapshot)
    assert record.capability.connector_icon_url == expected
