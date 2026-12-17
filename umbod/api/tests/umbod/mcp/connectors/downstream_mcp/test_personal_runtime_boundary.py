from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshService, PersonalRefreshTemporary

import pytest

from tests.umbod.core.connectors.downstream_mcp.personal_caller_support import captured_personal_caller
from tests.umbod.mcp.connectors.downstream_mcp.personal_runtime_support import execution_case, renewal_for
from tests.umbod.mcp.connectors.downstream_mcp.test_personal_execution_pipeline import provider_for, InvocationLog
from umbod.core.invocation import PermitAllConnectorInvocationPolicy
from dataclasses import replace
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from umbod.core.connectors.downstream_mcp.personal.connections import PersonalCallerProvider, UnavailablePersonalCaller
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalRuntimeUnavailable
from umbod.core.connectors.downstream_mcp.personal.tools import PersonalToolRuntime
from umbod.mcp.connectors.downstream_mcp.personal_runtime import McpPersonalToolRuntime

__all__ = ["runtime_case"]


@pytest.mark.asyncio
async def test_retained_runtime_recaptures_after_listing_before_execution(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    callers = AsyncMock(spec=PersonalCallerProvider)
    callers.get_caller.side_effect = [
        captured_personal_caller(runtime_case.query.key.principal, runtime_case.query.group_ids),
        UnavailablePersonalCaller(kind="unavailable"),
    ]
    runtime: PersonalToolRuntime = McpPersonalToolRuntime(
        callers, runtime_case.bundle.personal_tool_access, runtime_case.bundle.personal_runtime_credentials,
        execution.transport, lambda: runtime_case.query.now, "https://umbod.example", open_renewal=renewal_for(runtime_case),
    )
    provider = await provider_for(replace(execution, runtime=runtime, contexts=callers), PermitAllConnectorInvocationPolicy(), InvocationLog())
    assert len(await provider.list_tools()) == 1
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime.execute(execution.command)
    assert callers.get_caller.await_count == 2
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
