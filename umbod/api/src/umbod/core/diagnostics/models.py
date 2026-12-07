from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import Annotated, Literal, TypeAlias

from pydantic import ConfigDict, Field

from umbod.proxies import Model


class ApplicationFailureKind(Enum):
    CLEANUP_INVOCATION = ('Cleanup invocation failed', 'cleanup', 'run', 'invocation_failed')
    AGENT_BEHAVIOUR_RETENTION = ('Agent behaviour retention failed', 'agent_behaviour', 'purge', 'purge_failed')
    USAGE_PROJECTION = ('MCP usage projection dropped', 'mcp_usage', 'project', 'projection_failed')
    USAGE_OVERSIZED = ('MCP usage record dropped', 'mcp_usage', 'enqueue', 'oversized')
    USAGE_OVERFLOW = ('MCP usage queue full', 'mcp_usage', 'enqueue', 'overflow')
    USAGE_WRITE = ('MCP usage batch dropped', 'mcp_usage', 'append', 'retries_exhausted')
    USAGE_SHUTDOWN = ('MCP usage shutdown loss', 'mcp_usage', 'shutdown', 'shutdown_loss')
    USAGE_RETENTION = ('MCP usage retention failed', 'mcp_usage', 'prune', 'prune_failed')
    PERSONAL_OAUTH = ("Personal OAuth operation failed", "personal_oauth", "authorize", "oauth_failed")
    PERSONAL_OAUTH_CLEANUP = (
        "Personal OAuth attempt cleanup failed", "personal_oauth", "cleanup", "attempt_cleanup_failed",
    )
    DOWNSTREAM_DISCOVERY = (
        "Downstream MCP discovery failed", "downstream_mcp", "discover", "discovery_failed",
    )
    DOWNSTREAM_DISCOVERY_TASK_EXIT = (
        "Periodic downstream MCP discovery stopped", "downstream_mcp", "periodic_discovery", "unexpected_task_exit",
    )
    DOWNSTREAM_CAPABILITY_COLLISION = (
        "Downstream MCP capability collision", "downstream_mcp", "project_capabilities", "capability_collision",
    )
    MCP_RUNTIME_PROJECTION = (
        "MCP runtime projection synchronization failed", "mcp_runtime_projection", "synchronize", "synchronization_failed",
    )
    MCP_FILESYSTEM_STREAM_CLOSE = (
        "MCP filesystem stream cleanup failed", "mcp_filesystem", "close_read_stream", "stream_close_failed",
    )
    PORTABLE_DRAFT_SETTINGS = (
        "Portable connector draft settings unavailable", "portable_connector", "read_draft_settings", "settings_unavailable",
    )
    PORTABLE_DRAFT_VALIDATION_STARTUP = (
        "Portable connector draft validation could not initialize", "portable_connector",
        "initialize_draft_validation", "startup_failed",
    )
    PORTABLE_READINESS_RECHECK = (
        "Portable connector readiness recheck unavailable", "portable_connector", "recheck_readiness", "runtime_unavailable",
    )
    FAVICON_DISCOVERY_STRATEGY = (
        "Favicon discovery strategy failed", "favicon_discovery", "discover", "strategy_failed",
    )
    REST_METRICS = ("REST metrics recording failed", "rest_metrics", "record_request", "recorder_failed")
    MCP_PROTOCOL_METRICS_CLOCK = ("MCP protocol metrics clock failed", "mcp_protocol_metrics", "start_timing", "clock_failed")
    MCP_PROTOCOL_METRICS_REQUEST = ("MCP protocol metrics recording failed", "mcp_protocol_metrics", "record_request", "observation_failed")
    MCP_PROTOCOL_METRICS_TOOL_LIST = ("MCP tool list metrics recording failed", "mcp_protocol_metrics", "record_tool_list", "recorder_failed")
    CONNECTOR_LOOKUP = (
        "OpenAPI connector display name lookup failed", "openapi_codemode",
        "lookup_display_name", "lookup_failed",
    )
    SIGNAL_RECEIVER = ("Signal receiver failed", "signals", "deliver_signal", "receiver_failed")
    AUDIT_SINK = ("MCP audit logging failed", "mcp_audit", "record_activity", "sink_failed")


@dataclass(frozen=True)
class NoFailureContext:
    pass


@dataclass(frozen=True)
class RestFailureContext:
    method: str
    status_code: int
    normalized_route: str


@dataclass(frozen=True)
class CorrelatedFailureContext:
    trace_id: str
    span_id: str | None


@dataclass(frozen=True)
class ConnectorLookupFailureContext:
    connector_id: str
    operation_name: str


@dataclass(frozen=True)
class SignalFailureContext:
    receiver_name: str


class RuntimeProjectionPhase(StrEnum):
    BOOTSTRAP = "bootstrap"
    POLL = "poll"


class RuntimeProjectionStage(StrEnum):
    CHECKPOINT_READ = "checkpoint_read"
    EVENT_READ = "event_read"
    RECONCILE = "reconcile"
    CHECKPOINT_WRITE = "checkpoint_write"


@dataclass(frozen=True)
class RuntimeProjectionFailureContext:
    phase: RuntimeProjectionPhase
    stage: RuntimeProjectionStage
    last_applied_sequence: int


FailureContext: TypeAlias = (
    NoFailureContext | RestFailureContext | CorrelatedFailureContext
    | ConnectorLookupFailureContext | SignalFailureContext | RuntimeProjectionFailureContext
)
FailureAttribute: TypeAlias = Literal[
    "event.name", "component", "operation", "reason", "outcome", "failure.origin",
    "exception.type", "exception.stacktrace", "method", "status_code",
    "normalized_route", "connector.id_hash", "operation.name_hash",
    "receiver.name", "receiver.name_hash", "oauth.stage", "oauth.reason",
    "oauth.downstream.response_received", "oauth.downstream.http.status_code",
    "discovery.reason", "discovery.stage", "discovery.elapsed_ms", "discovery.timeout_ms",
    "discovery.downstream.http.status_code", "failure_count",
    "collision.kind", "collision.identifier_hash", "collision.entry_count",
    "projection.phase", "projection.stage", "projection.last_applied_sequence",
]


class ApplicationFailure(Model):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    kind: ApplicationFailureKind
    attributes: tuple[tuple[FailureAttribute, Annotated[str, Field(max_length=4096)] | int | bool], ...] = Field(max_length=18)
    correlation: CorrelatedFailureContext | NoFailureContext
