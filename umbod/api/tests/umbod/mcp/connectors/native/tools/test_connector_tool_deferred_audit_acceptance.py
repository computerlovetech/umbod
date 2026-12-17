from tests.support.tool_exposure import provider_exposure
from tests.support.native_tool_states import enabled_native_tool_states, native_tool_options
from umbod.logging import create_application_failure_signal
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from tests.persistence_runtime import create_inmemory_runtime
import json
from collections.abc import Callable
from dataclasses import dataclass
from io import StringIO
from typing import Any
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.signals import SignalToolExecutionPipelineFactory
from tests.support.mcp_metrics import InMemoryMcpMetricsRecorder

import pytest
from fastmcp import Client, FastMCP
from pydantic import SecretStr
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.invocation import PermitAllConnectorInvocationPolicy
from tests.support.public_tools import register_public_connector_tools
from umbod.mcp.logging import McpAuditIdentityAdapter, McpAuditRecorder, StdoutMcpAuditEventSink, StructuredMcpAuditFormatter, create_default_mcp_tool_invocation_log_sink
from umbod.mcp.middleware import McpAuditMiddleware
from tests.support.connector_plugins import SlackAdminConfiguration

@dataclass
class ConnectorToolMapping:
    connector_id: str
    operation_name: str
    description: str
    operation: Callable[..., dict[str, Any]]

@pytest.mark.asyncio
async def test_deferred_execution_audits_outer_and_resolved_connector_identities() -> None:
    (mcp, audit_stream) = await _audited_deferred()
    async with Client(mcp) as client:
        await client.call_tool('execute_tool', {'tool_name': 'slack_list_readable_channels', 'arguments': {'limit': 5}})
    records = _records(audit_stream)
    assert {record['attributes']['mcp.tool.name'] for record in records} == {'execute_tool', 'slack_list_readable_channels'}
    resolved = next((record['attributes'] for record in records if record['attributes']['mcp.tool.name'] == 'slack_list_readable_channels'))
    assert resolved['mcp.connector.id'] == 'slack'
    assert resolved['mcp.operation.name'] == 'list_readable_channels'
    assert all((record['attributes']['mcp.audit.activity_type'] == 'tool_invocation' for record in records))

@pytest.mark.asyncio
async def test_deferred_search_is_audit_visible_as_search_tools_invocation() -> None:
    (mcp, audit_stream) = await _audited_deferred()
    async with Client(mcp) as client:
        await client.call_tool('search_tools', {'query': 'channels'})
    records = _records(audit_stream)
    assert len(records) == 1
    assert records[0]['attributes']['mcp.audit.activity_type'] == 'tool_invocation'
    assert records[0]['attributes']['mcp.tool.name'] == 'search_tools'
    assert records[0]['attributes']['mcp.audit.outcome'] == 'success'

async def _audited_deferred() -> tuple[FastMCP, StringIO]:
    application_failures = create_application_failure_signal()
    configurations = InMemoryConnectorCurrentConfigurationStore()
    await configurations.save_current_configuration('slack', SlackAdminConfiguration(workspace_name='Computerlove', bot_token=SecretStr('xoxb-valid'), default_channel_id='C-PROJECT-ALPHA'))
    publications = ConnectorPublishingStoreService(create_inmemory_runtime().database, PUBLICATION_STATE_TABLE)
    await publications.publish_connector('slack')
    stream = StringIO()
    audit_recorder = McpAuditRecorder(StdoutMcpAuditEventSink(StructuredMcpAuditFormatter(), stream), 'test', application_failures=application_failures)
    mcp = FastMCP(name='test', middleware=[McpAuditMiddleware(audit_recorder, McpAuditIdentityAdapter(), exposure_mode='deferred', sensitive_tool_names=frozenset(), administrator_tools_enabled=False)])
    signals = create_mcp_signals(create_default_mcp_tool_invocation_log_sink(), InMemoryMcpMetricsRecorder(), audit_recorder, application_failures=application_failures)
    await register_public_connector_tools(
        mcp,
        connector_code_execution_timeout_seconds=30.0,
        signals=signals,
        execution_pipelines=SignalToolExecutionPipelineFactory(signals, PermitAllConnectorInvocationPolicy()),
        connector_registrations=[{'id': 'slack', 'display_name': 'Slack', 'capability_description': 'Access connector capabilities.', 'description': 'Slack', 'configuration_schema': SlackAdminConfiguration}],
        connector_configuration_store=configurations,
        connector_publishing_store=publications,
        **native_tool_options(enabled_native_tool_states(("slack", "list_readable_channels"))),
        connector_tool_mappings=[ConnectorToolMapping('slack', 'list_readable_channels', 'List Slack channels.', lambda limit: {'channels': []})],
        provider_exposure=provider_exposure('deferred', "slack"),
    )
    return (mcp, stream)

def _records(stream: StringIO) -> list[dict[str, Any]]:
    records = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    return [record for record in records if record['attributes']['mcp.audit.activity_type'] == 'tool_invocation']
