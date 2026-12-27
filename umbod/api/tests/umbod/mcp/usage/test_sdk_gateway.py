from typing import Literal

import pytest

from tests.support import sdk_provider
from umbod.core.usage.models import ConnectorUsageToolTarget, UsageOwner, UsageTool
from umbod.mcp.logging.audit.identity import McpAuditIdentityAdapter
from umbod.mcp.signals.events import McpInvocationActor
from umbod.mcp.usage.receivers import InvocationUsageReceiver, UsageCompletionProjection

from .test_receivers import AdmissionCollector


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred", "codemode"])
async def test_gateway_records_one_managed_business_identity(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred", "codemode"],
) -> None:
    actor = McpInvocationActor(usage_owner=UsageOwner(kind="owned", owner_id="a" * 64))
    monkeypatch.setattr(McpAuditIdentityAdapter, "invocation_actor", lambda self, context: actor)
    admission = AdmissionCollector()
    receiver = InvocationUsageReceiver(UsageCompletionProjection(admission, "test", lambda: 999))
    async with sdk_provider.session(monkeypatch, "exact", exposure=exposure) as session:
        session.server.invocation_signals.invocation_completed.connect("test.sdk.usage", receiver)
        operation = "hallo_world"
        name = session.public_name(operation)
        if exposure == "codemode":
            assert (await session.execute_code(f"{session.code_name(operation)}()"))["outcome"] == "success"
        elif exposure == "deferred":
            await session.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
        else:
            await session.client.call_tool(name, {})
        assert session.guest.invocations == [operation]
        record, = admission.records
        assert record.outcome == "success"
        assert isinstance(record.tool, UsageTool)
        assert record.tool.tool_name == name
        assert record.tool.target == ConnectorUsageToolTarget(
            kind="connector", connector_kind="sdk", connector_id=session.permission_id, capability_key=operation,
        )
