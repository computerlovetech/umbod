from collections.abc import Sequence
from time import monotonic_ns

from starlette.routing import BaseRoute
from starlette.types import ASGIApp

from ..transformation import AccessLogTransformation
from .asgi import AccessLogMiddleware
from .queued import QueuedAccessLog, offload_access_log_write
from .routing import RegisteredRouteTemplates
from .stdout import StdoutAccessLogSink


def create_access_log_delivery() -> QueuedAccessLog:
    return QueuedAccessLog(
        AccessLogTransformation(StdoutAccessLogSink()), offload=offload_access_log_write, capacity=1024, drain_timeout=1.0,
    )


def with_access_logging(application: ASGIApp, routes: Sequence[BaseRoute], delivery: QueuedAccessLog) -> ASGIApp:
    return AccessLogMiddleware(
        application, delivery, RegisteredRouteTemplates(routes), monotonic_ns, delivery.observation_failed,
    )


__all__ = ["QueuedAccessLog", "create_access_log_delivery", "with_access_logging"]
