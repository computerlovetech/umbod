from time import perf_counter
from typing import Optional, Sequence, cast

from fastapi.routing import iter_route_contexts
from pydantic import ValidationError
from starlette._utils import get_route_path
from starlette.routing import BaseRoute, Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, RestFailureContext, report_application_failure
from umbod.core.signals import SignalPublisher
from umbod.rest.metrics.models import CompletedRestRequest
from umbod.rest.metrics.recorder import RestMetricsRecorder


KNOWN_METHODS = frozenset({"DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"})


class AdminRestMetricsMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        recorder: RestMetricsRecorder,
        routes: Sequence[BaseRoute],
        mount_path: str,
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        self.application_failures = application_failures
        self.app = app
        self.recorder = recorder
        self.routes = tuple(iter_route_contexts(routes))
        self.mount_path = mount_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        normalized_route = self._matched_route(scope)
        if normalized_route is None:
            await self.app(scope, receive, send)
            return
        started_at = perf_counter()
        status_code = 500

        async def capture_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] != "http.response.start":
                await send(message)
                return
            response_status = cast(int, message["status"])
            await send(message)
            status_code = response_status

        try:
            await self.app(scope, receive, capture_status)
        finally:
            self._record_completed_request(scope, normalized_route, status_code, started_at)

    def _record_completed_request(
        self,
        scope: Scope,
        normalized_route: str,
        status_code: int,
        started_at: float,
    ) -> None:
        method = scope["method"].upper()
        bounded_method = method if method in KNOWN_METHODS else "OTHER"
        context = RestFailureContext(bounded_method, status_code, normalized_route)
        status_class = f"{status_code // 100}xx"
        duration_seconds = max(perf_counter() - started_at, 1e-12)
        try:
            request = CompletedRestRequest(
                method=bounded_method,
                normalized_route=normalized_route,
                status_class=status_class,
                duration_seconds=duration_seconds,
            )
        except ValidationError as error:
            self._report_metrics_failure(error, context)
            return
        self._record_best_effort(request, context)

    def _record_best_effort(self, request: CompletedRestRequest, context: RestFailureContext) -> None:
        try:
            self.recorder.record_completed_request(request)
        except Exception as error:
            self._report_metrics_failure(error, context)

    def _report_metrics_failure(self, error: Exception, context: RestFailureContext) -> None:
        report_application_failure(self.application_failures, ApplicationFailureKind.REST_METRICS, error, context)

    def _matched_route(self, scope: Scope) -> Optional[str]:
        if self.mount_path:
            path = get_route_path(scope)
            if not path.startswith(self.mount_path + "/"):
                return None
            scope = {**scope, "path": path[len(self.mount_path):], "root_path": ""}
        for route in self.routes:
            match, _ = route.matches(scope)
            if match in (Match.FULL, Match.PARTIAL):
                route_path = getattr(route, "path", None)
                if isinstance(route_path, str):
                    return f"/admin{route_path}"
        return None
