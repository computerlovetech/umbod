from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client, FastMCP

from tests.umbod.mcp.agent_session_support import agent_application
from tests.umbod.mcp.connectors.downstream_mcp.discovery_query_support import discovery_query_case, publish_shared_tools
from umbod.core.connectors.downstream_mcp.stores import create_downstream_mcp_stores
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey
from umbod.core.invocation.policy_store import CONNECTOR_INVOCATION_POLICY_TABLE
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.persistence import ReadSession
from umbod.mcp.connectors.downstream_mcp.personal_runtime import PersonalToolReservationMiddleware


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_count", (1, 40))
async def test_tool_listing_definition_scans_do_not_scale_with_tool_count(tool_count: int) -> None:
    case = await discovery_query_case(tool_count)
    public = FastMCP("discovery-budget", providers=[case.provider], middleware=[PersonalToolReservationMiddleware(case.provider)])
    async with Client(public) as client:
        case.definitions.reset_mock()
        tools = await client.list_tools()
    assert len(tools) == tool_count
    case.definitions.list.assert_not_called()
    case.definitions.get.assert_not_called()
    case.catalogs.get.assert_not_called()
    case.credentials.get.assert_not_called()
    case.clients.create.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_count", (1, 40))
async def test_managed_list_and_search_use_one_bulk_policy_refresh_and_no_policy_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_count: int,
) -> None:
    async with agent_application(tmp_path, "deferred") as session, session.mcp_client() as client:
        stores = await create_downstream_mcp_stores(
            session.ciphers.downstream_mcp, session.database,
            oauth_application_encryption_available=session.ciphers.oauth_application_encryption_available,
        )
        await publish_shared_tools(
            tool_count, stores.definitions, stores.credentials, stores.catalogs, stores.publishing, stores.activations,
        )
        await session.server.downstream_mcp_discovery_runtime.reconcile()
        refs = tuple(ConnectorCapabilityRef("shared", "tool", f"tool_{i}") for i in range(tool_count))
        await session.set_direct(0, *refs)
        await session.set_ask(ConnectorInvocationPolicyKey("downstream_mcp", "shared", "tool_0"))
        open_read = session.database.read_session
        queries: list[str] = []

        @asynccontextmanager
        async def counted() -> AsyncIterator[ReadSession]:
            async with open_read() as read:
                with monkeypatch.context() as tracking:
                    one, many = AsyncMock(wraps=read.find_one), AsyncMock(wraps=read.find_many)
                    tracking.setattr(read, "find_one", one)
                    tracking.setattr(read, "find_many", many)
                    yield read
                for name, query in (("one", one), ("many", many)):
                    queries.extend(name for call in query.await_args_list if call.args[0] == CONNECTOR_INVOCATION_POLICY_TABLE)

        monkeypatch.setattr(session.database, "read_session", counted)
        await session.refresh_policies()
        assert queries == ["many"]
        queries.clear()
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert set(tools) == {"search_tools", "execute_tool"}
        assert ("Shared:" in tools["search_tools"].description) == (tool_count > 1)
        result = await client.call_tool("search_tools", {"query": "Shared tool", "limit": 50})
        assert result.structured_content is not None
        assert {match["tool_name"] for match in result.structured_content["matches"]} == {
            f"Shared_tool_{i}" for i in range(1, tool_count)
        }
        assert not queries


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_count", (1, 40))
@pytest.mark.parametrize("discovery", ("list", "search"))
async def test_initialized_discovery_never_reads_catalog_or_credentials(tool_count: int, discovery: str) -> None:
    case = await discovery_query_case(tool_count)
    if discovery == "list":
        tools = await case.provider.list_tools()
    else:
        tools = await case.provider.eligible_search_candidates()
    assert len(tools) == tool_count
    case.catalogs.get.assert_not_called()
    case.credentials.get.assert_not_called()
    case.definitions.list.assert_not_called()
    case.definitions.get.assert_not_called()
    case.publishing.is_published.assert_not_called()
    case.clients.create.assert_not_called()
