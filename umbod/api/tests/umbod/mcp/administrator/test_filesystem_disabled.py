import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import pytest_asyncio
from fastmcp import Client
from jsonschema import Draft202012Validator
from mcp.types import Tool

from tests.mcp_fixtures import build_test_mcp
from tests.mcp_telemetry_fixtures import RecordingApplicationMetricsRecorder, RecordingAuditSink, RecordingMetricsServerFactory
from umbod.config import AppConfig
from umbod.logging import create_application_failure_signal
from umbod.mcp.logging import McpAuditRecorder
from umbod.mcp.logging.invocation.formatting import StructuredMcpToolInvocationLogFormatter
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import ADMIN_TOOLS, NAMESPACE_ID, application, application_settings, transport

NAMESPACE_REQUESTS = [
    ("admin_discover", {"operation": "list_namespaces"}),
    ("admin_apply", {"operation": "create_namespace", "namespace": {"name": "Shared", "groups": []}}),
    ("admin_apply", {"operation": "update_namespace", "namespace_id": NAMESPACE_ID,
                    "namespace": {"name": "Shared", "groups": [], "expected_revision": 1}}),
]
REMAINING_OPERATIONS = {
    "admin_discover": {"list_connectors", "list_groups", "list_permission_targets", "search_users"},
    "admin_inspect": {"read_connector_configuration", "read_group_permissions"},
    "admin_apply": {"update_connector_configuration", "update_group_permissions"},
}


def _without_filesystem(settings: AppConfig) -> AppConfig:
    return settings.model_copy(update={"filesystem": settings.filesystem.model_copy(update={"enabled": False})})


@pytest.fixture
def telemetry() -> McpTelemetryDependencies:
    failures = create_application_failure_signal()
    return McpTelemetryDependencies(
        audit_recorder=McpAuditRecorder(RecordingAuditSink(), "administrator", failures),
        metrics_recorder=RecordingApplicationMetricsRecorder(),
        invocation_log_sink=InMemoryMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter()),
        metrics_server_factory=RecordingMetricsServerFactory(),
        application_failures=failures,
    )


@asynccontextmanager
async def administrator_client(telemetry: McpTelemetryDependencies) -> AsyncIterator[Client[Any]]:
    settings = _without_filesystem(application_settings())
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as connected:
        yield connected


@pytest_asyncio.fixture
async def descriptors(telemetry: McpTelemetryDependencies) -> dict[str, Tool]:
    async with administrator_client(telemetry) as client:
        return {tool.name: tool for tool in await client.list_tools()}


def _operations(descriptor: Tool) -> set[str]:
    return {
        branch["properties"]["operation"]["const"]
        for branch in descriptor.input_schema["properties"]["request"]["oneOf"]
    }


def test_operation_catalogue_has_no_shared_namespace_operation(descriptors: dict[str, Tool]) -> None:
    assert set(descriptors) == ADMIN_TOOLS
    assert {
        name: _operations(descriptor) for name, descriptor in descriptors.items()
    } == REMAINING_OPERATIONS


def test_operation_help_and_schemas_do_not_mention_namespaces(descriptors: dict[str, Tool]) -> None:
    for descriptor in descriptors.values():
        published = descriptor.model_dump_json().lower()
        assert "namespace" not in published


@pytest.mark.parametrize(
    ("tool_name", "arguments"), NAMESPACE_REQUESTS,
)
def test_shared_namespace_requests_are_not_valid_input(
    descriptors: dict[str, Tool], tool_name: str, arguments: dict[str, Any],
) -> None:
    assert not Draft202012Validator(descriptors[tool_name].input_schema).is_valid({"request": arguments})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "arguments"), NAMESPACE_REQUESTS,
)
async def test_shared_namespace_operations_cannot_be_invoked(
    telemetry: McpTelemetryDependencies, tool_name: str, arguments: dict[str, Any],
) -> None:
    async with administrator_client(telemetry) as client:
        result = await client.call_tool(tool_name, {"request": arguments}, raise_on_error=False)
        unknown = await client.call_tool(
            tool_name, {"request": {**arguments, "operation": "unknown"}}, raise_on_error=False,
        )

    assert result.is_error
    assert result.content[0].text == unknown.content[0].text
    assert result.content[0].text.startswith("invalid_arguments")
    assert "request.operation" in result.content[0].text


@pytest.mark.asyncio
async def test_other_administrator_operations_work_without_the_filesystem(
    telemetry: McpTelemetryDependencies,
) -> None:
    async with administrator_client(telemetry) as client:
        connectors = await client.call_tool("admin_discover", {"request": {"operation": "list_connectors"}})
        targets = await client.call_tool("admin_discover", {"request": {"operation": "list_permission_targets"}})
        users = await client.call_tool("admin_discover", {"request": {"operation": "search_users", "query": "Ada"}})
        applied = await client.call_tool("admin_apply", {"request": {
            "operation": "update_group_permissions", "group_id": "engineering",
            "connectors": [{"connector_id": "absent", "permission_status": "disabled"}],
        }})
        groups = await client.call_tool("admin_discover", {"request": {"operation": "list_groups"}})
        permissions = await client.call_tool("admin_inspect", {"request": {
            "operation": "read_group_permissions", "group_id": "engineering",
        }})

    assert connectors.structured_content["result"]["operation"] == "list_connectors"
    assert targets.structured_content["result"]["operation"] == "list_permission_targets"
    assert users.structured_content["result"]["result"] == {"users": [], "has_more": False}
    assert applied.structured_content["result"]["result"] == {"group_id": "engineering", "status": "applied"}
    assert [group["group_id"] for group in groups.structured_content["result"]["result"]] == ["engineering"]
    assert permissions.structured_content["result"]["result"]["group_id"] == "engineering"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_shared_hosting_offers_namespace_operations_only_with_the_filesystem(enabled: bool) -> None:
    settings = application_settings()
    settings = settings.model_copy(update={
        "mcp_administrator": settings.mcp_administrator.model_copy(update={"hosting": "shared"}),
    })
    if not enabled:
        settings = _without_filesystem(settings)
    server = await build_test_mcp(settings, connector_registrations=[])
    try:
        tools = {tool.name: tool for provider in server.providers for tool in await provider.list_tools()}
    finally:
        await server.persistence_runtime.shutdown()

    assert set(tools) >= ADMIN_TOOLS
    assert ("list_namespaces" in json.dumps(tools["admin_discover"].parameters)) is enabled
    assert ("create_namespace" in json.dumps(tools["admin_apply"].parameters)) is enabled
    assert ("namespace" in tools["admin_discover"].description) is enabled
    assert ("namespace" in tools["admin_apply"].description) is enabled
