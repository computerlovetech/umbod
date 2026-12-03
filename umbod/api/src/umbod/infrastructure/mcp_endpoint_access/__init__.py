from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from umbod.core.connectors.downstream_mcp.endpoint_access import (
    AnonymousMcpInitialization,
)
from umbod.core.network import McpAddressPolicy, checked_http_connection_pool

from .adapter import PublicMcpInitialization

__all__ = ["open_anonymous_mcp_initialization"]


@asynccontextmanager
async def open_anonymous_mcp_initialization(*, require_public_ip: bool) -> AsyncIterator[
    AnonymousMcpInitialization
]:
    address_policy = McpAddressPolicy(require_public_ip=require_public_ip)
    async with checked_http_connection_pool(max_connections=1, validate_address=address_policy.validate) as pool:
        yield PublicMcpInitialization(
            pool, timeout_seconds=10, maximum_response_bytes=262_144
        )
