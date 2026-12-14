from collections.abc import Mapping
from typing import Protocol

from umbod.hosting.http_logging import configure_http_log_adapters
from umbod.log_adapters import StructuredLogAdapter
from umbod.logging import configure_warning_promotion

_SESSION_MANAGER = "mcp.server.streamable_http_manager"


class LoggingConfigurator(Protocol):
    def __call__(
        self, service_name: str, level: str, /, *, adapters: Mapping[str, StructuredLogAdapter],
    ) -> None: ...


def configure_mcp_logging(service_name: str, level: str, configure: LoggingConfigurator) -> None:
    from umbod.mcp.logging.auth import (
        adapt_auth_middleware_log, adapt_client_metadata_log, adapt_jwt_log, adapt_oauth_proxy_log,
    )
    from umbod.mcp.logging.sdk import adapt_session_manager_log, adapt_transport_log

    configure_warning_promotion(_SESSION_MANAGER, level)
    configure(service_name, level, adapters={
        **configure_http_log_adapters(level),
        "fastmcp.server.auth.oauth_proxy.proxy": adapt_oauth_proxy_log,
        "fastmcp.server.auth.cimd": adapt_client_metadata_log,
        "fastmcp.server.auth.providers.jwt": adapt_jwt_log,
        "fastmcp.server.auth.middleware": adapt_auth_middleware_log,
        "mcp.server.streamable_http": adapt_transport_log,
        _SESSION_MANAGER: adapt_session_manager_log,
    })
