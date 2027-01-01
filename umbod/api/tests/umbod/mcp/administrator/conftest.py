from collections.abc import AsyncIterator

import pytest_asyncio
from fastmcp import Client
from mcp.types import Tool

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    new_telemetry,
    transport,
)
from umbod.core.persistence import PersistenceRuntime


@pytest_asyncio.fixture
async def shared_persistence() -> AsyncIterator[PersistenceRuntime]:
    persistence = await prepared_inmemory_runtime()
    try:
        yield persistence
    finally:
        await persistence.shutdown()


async def _discover_descriptors() -> tuple[str, ...]:
    settings = application_settings()
    async with application(settings, new_telemetry()) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        tools = await client.list_tools()
    return tuple(tool.model_dump_json(by_alias=True) for tool in tools)


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def descriptor_snapshot(reuse_tool_schemas: bool) -> tuple[str, ...] | None:
    return await _discover_descriptors() if reuse_tool_schemas else None


@pytest_asyncio.fixture
async def descriptors(descriptor_snapshot: tuple[str, ...] | None) -> dict[str, Tool]:
    snapshot = descriptor_snapshot if descriptor_snapshot is not None else await _discover_descriptors()
    tools = (Tool.model_validate_json(data) for data in snapshot)
    return {tool.name: tool for tool in tools}
