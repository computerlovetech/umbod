import ssl

import httpcore2

from umbod.core.connectors.downstream_mcp.management import utc_clock
from umbod.core.connectors.downstream_mcp.personal.tools import PersonalMcpTransport, PersonalRuntimeLimits

from umbod.core.connectors.downstream_mcp.adapters.personal_runtime.network import SystemAddressResolver

from umbod.core.network import McpAddressPolicy

from .client import create_personal_mcp_client
from .personal_transport import FastMCPPersonalMcpTransport


def create_personal_mcp_transport(*, require_public_ip: bool) -> PersonalMcpTransport:
    return FastMCPPersonalMcpTransport(
        limits=PersonalRuntimeLimits(operation_timeout_seconds=30, maximum_response_bytes=1048576, maximum_total_bytes=4194304, maximum_request_bytes=1048576, maximum_tool_pages=16),
        clock=utc_clock, resolver=SystemAddressResolver(), backend_factory=httpcore2.AnyIOBackend,
        ssl_context=ssl.create_default_context(), address_policy=McpAddressPolicy(require_public_ip=require_public_ip),
        client_factory=create_personal_mcp_client, pool_factory=httpcore2.AsyncConnectionPool,
    )
