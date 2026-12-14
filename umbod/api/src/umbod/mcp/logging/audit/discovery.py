import logging
from dataclasses import dataclass

from umbod.core.diagnostics import ApplicationFailure, PublishingSignalFailureHandler
from umbod.core.signals import Signal, SignalPublisher


@dataclass(frozen=True, slots=True)
class _Discovery:
    exposure_mode: str
    authenticated: bool
    session_present: bool


@dataclass(frozen=True, slots=True)
class ClientInitialized(_Discovery):
    pass


@dataclass(frozen=True, slots=True)
class ToolsListed(_Discovery):
    tool_count: int


def _log_discovery(event: ClientInitialized | ToolsListed) -> None:
    logger = logging.getLogger("umbod.mcp.middleware.audit")
    if not logger.isEnabledFor(logging.DEBUG):
        return
    attributes: dict[str, str | bool | int] = {
        "mcp_exposure_mode": event.exposure_mode,
        "mcp_authenticated": event.authenticated,
        "mcp_session_present": event.session_present,
    }
    if isinstance(event, ToolsListed):
        logger.debug("MCP tools listed", extra={**attributes, "mcp_event": "tools/list", "mcp_tool_count": event.tool_count})
    else:
        logger.debug("MCP client initialized", extra={**attributes, "mcp_event": "initialize"})


def create_discovery_signal(failures: SignalPublisher[ApplicationFailure]) -> SignalPublisher[ClientInitialized | ToolsListed]:
    signal = Signal[ClientInitialized | ToolsListed](PublishingSignalFailureHandler(failures))
    signal.connect("mcp.discovery.logging", _log_discovery)
    return signal
