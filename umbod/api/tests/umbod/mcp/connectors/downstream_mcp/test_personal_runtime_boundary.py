from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshService, PersonalRefreshTemporary

import pytest

from tests.umbod.mcp.connectors.downstream_mcp.personal_runtime_support import execution_case
from tests.umbod.mcp.connectors.downstream_mcp.test_personal_execution_pipeline import provider_for, InvocationLog
from umbod.core.invocation import PermitAllConnectorInvocationPolicy
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalRuntimeUnavailable
from umbod.mcp.connectors.downstream_mcp.personal_runtime import McpPersonalToolRuntime

__all__ = ["runtime_case"]


@pytest.mark.asyncio
async def test_retained_runtime_recaptures_after_listing_before_execution(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    assert len(await provider.list_tools()) == 1
    execution.contexts.contexts.clear()
    with pytest.raises(PersonalRuntimeUnavailable):
        await execution.runtime.execute(execution.command)
    assert execution.transport.calls == []


@pytest.mark.asyncio
async def test_temporary_renewal_error_allows_later_retry_without_reconnection(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    renewal = AsyncMock(spec=PersonalRefreshService)
    renewal.renew.side_effect = PersonalRefreshTemporary("private provider response")
    open_renewal = Mock(return_value=nullcontext(renewal))
    runtime = McpPersonalToolRuntime(
        execution.contexts, runtime_case.bundle.personal_tool_access, runtime_case.bundle.personal_runtime_credentials,
        execution.transport, lambda: runtime_case.query.now + timedelta(days=1), "https://umbod.example",
        open_renewal=open_renewal,
    )
    result = await runtime.execute(execution.command)
    open_renewal.assert_called_once_with(execution.contexts.contexts[0])
    renewal.renew.assert_awaited_once()
    assert result.result["isError"] is True
    assert result.result["content"] == [{
        "type": "text",
        "text": "Access renewal is temporarily unavailable. Wait a moment, then retry only if safe.",
    }]
    assert execution.transport.calls == []
