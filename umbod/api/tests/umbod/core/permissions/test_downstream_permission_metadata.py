from datetime import UTC, datetime

import pytest
from mcp.types import Tool

from umbod.core.capabilities import (
    InMemoryCapabilityCatalog,
    UnrestrictedCapabilityActivation,
    UnrestrictedCapabilityPublication,
    UnrestrictedCapabilityReadiness,
)
from umbod.core.capabilities.domain import ReadOnlyHint
from umbod.core.connectors.downstream_mcp.adapters.tool_mapping import bind_tool, map_sdk_tool
from umbod.core.connectors.downstream_mcp.catalog.capability_catalog import normalize_catalog
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition, ToolCatalogSnapshot
from umbod.core.permissions.catalog import CapabilityPermissionCatalog


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("annotation_payload", "expected_hint"),
    [
        ({}, "unknown"),
        ({"annotations": {"title": "Find record"}}, "unknown"),
        ({"annotations": {"readOnlyHint": True}}, True),
        ({"annotations": {"readOnlyHint": False}}, False),
    ],
    ids=["omitted-annotations", "omitted-hint", "explicit-true", "explicit-false"],
)
async def test_assignable_downstream_tools_expose_descriptions_and_declared_read_only_hints(
    annotation_payload: dict[str, object], expected_hint: ReadOnlyHint,
) -> None:
    tool = Tool.model_validate({
        "name": "find_record",
        "title": "Find record",
        "description": "Fetch a record by its ID.",
        "inputSchema": {"type": "object"},
        **annotation_payload,
    })
    definition = NoAuthConnectorDefinition(
        connector_id="records",
        display_name="Records",
        endpoint_url="https://records.example/mcp",
    )
    snapshot = ToolCatalogSnapshot(
        connector_id=definition.connector_id,
        discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
        tools=(bind_tool(definition.connector_id, map_sdk_tool(tool)),),
    )
    records = normalize_catalog(definition, snapshot)
    catalog = CapabilityPermissionCatalog(
        InMemoryCapabilityCatalog(tuple(record.capability for record in records)),
        "downstream_mcp",
        UnrestrictedCapabilityPublication(),
        UnrestrictedCapabilityActivation(),
        UnrestrictedCapabilityReadiness(),
        validate_connector_availability=True,
        validate_tool_availability=True,
        include_connector_without_tools=False,
    )

    (target,) = (await catalog.list_assignable_targets()).capabilities

    assert target.description == "Fetch a record by its ID."
    assert target.read_only_hint == expected_hint
