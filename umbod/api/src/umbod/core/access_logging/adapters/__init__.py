from collections.abc import Sequence
from time import monotonic_ns

from starlette.routing import BaseRoute
from starlette.types import ASGIApp

from ..transformation import AccessLogTransformation
from .asgi import AccessLogMiddleware
from .routing import RegisteredRouteTemplates
from .stdout import StdoutAccessLogSink


def with_access_logging(application: ASGIApp, routes: Sequence[BaseRoute], *, enabled: bool) -> ASGIApp:
    if not enabled:
        return application
    return AccessLogMiddleware(
        application,
        AccessLogTransformation(StdoutAccessLogSink()),
        RegisteredRouteTemplates(routes),
        monotonic_ns,
    )


__all__ = ["with_access_logging"]
