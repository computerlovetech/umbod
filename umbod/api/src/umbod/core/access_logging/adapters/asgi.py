from collections.abc import Callable
from enum import Enum, auto

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from umbod.http_metadata import http_request_context
from umbod.tracing import current_trace

from ..models import AccessCorrelation, AccessMethod, AccessObservation, NoRequestBodySize, NoResponseStatus, RequestBodySize, TracedAccessCorrelation
from ..ports import AccessLogObserver
from .routing import DispatchRoute, RegisteredRouteTemplates


class _ClockUnavailable(Enum):
    READING_FAILED = auto()


class AccessLogMiddleware:
    def __init__(
        self,
        application: ASGIApp,
        observer: AccessLogObserver,
        routes: RegisteredRouteTemplates,
        monotonic_ns: Callable[[], int],
        observation_failed: Callable[[], None],
    ) -> None:
        self._application = application
        self._observer = observer
        self._routes = routes
        self._monotonic_ns = monotonic_ns
        self._observation_failed = observation_failed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._application(scope, receive, send)
            return

        with http_request_context(scope) as request_id:
            trace = current_trace()
            correlation = (
                TracedAccessCorrelation(request_id=request_id, trace_id=trace.trace_id, span_id=trace.span_id)
                if trace else AccessCorrelation(request_id=request_id)
            )
            await self._observe(scope, receive, send, correlation)

    async def _observe(self, scope: Scope, receive: Receive, send: Send, correlation: AccessCorrelation) -> None:
        started_at = self._read_clock()
        if started_at is _ClockUnavailable.READING_FAILED:
            await self._application(scope, receive, send)
            return
        selection = self._routes.start_request(scope)

        response_started = False
        client_disconnect_observed = False
        disconnect_route = DispatchRoute.UNMATCHED.value
        received_body_bytes = 0
        body_size_unavailable = False
        request_body_size: RequestBodySize = NoRequestBodySize.NOT_OBSERVED

        def observe(status: int | NoResponseStatus, elapsed_ns: int, body_size: RequestBodySize) -> None:
            try:
                route = self._routes.selected_template(scope, selection)
                self._observer.observe(AccessObservation(
                    method=AccessMethod.from_http_token(scope["method"]),
                    route_template=disconnect_route if route == DispatchRoute.UNMATCHED.value else route,
                    status_code=status,
                    elapsed_ns=elapsed_ns,
                    correlation=correlation,
                    request_body_size=body_size,
                    client_disconnect_observed=client_disconnect_observed,
                ))
            except Exception:
                self._observation_failed()

        async def receive_with_observation() -> Message:
            nonlocal client_disconnect_observed, disconnect_route, received_body_bytes, request_body_size, body_size_unavailable
            message = await receive()
            if response_started:
                return message
            message_type = message.get("type")
            if type(message_type) is not str:
                self._observation_failed()
                return message
            if message_type == "http.request" and not body_size_unavailable:
                body = message.get("body", b"")
                more_body = message.get("more_body", False)
                if type(body) is not bytes or type(more_body) is not bool:
                    body_size_unavailable = True
                    request_body_size = NoRequestBodySize.NOT_OBSERVED
                    self._observation_failed()
                else:
                    received_body_bytes += len(body)
                    if not more_body:
                        request_body_size = received_body_bytes
            elif message_type == "http.disconnect" and not client_disconnect_observed:
                client_disconnect_observed = True
                disconnect_route = self._routes.selected_template(scope, selection)
            return message

        async def send_with_observation(message: Message) -> None:
            nonlocal response_started
            if message["type"] != "http.response.start" or response_started:
                await send(message)
                return
            finished_at = self._read_clock()
            status = message.get("status")
            body_size_at_response_start = request_body_size
            await send(message)
            response_started = True
            if finished_at is _ClockUnavailable.READING_FAILED:
                return
            if type(status) is not int:
                self._observation_failed()
                return
            observe(status, finished_at - started_at, body_size_at_response_start)

        try:
            await self._application(scope, receive_with_observation, send_with_observation)
        finally:
            if not response_started:
                finished_at = self._read_clock()
                if finished_at is not _ClockUnavailable.READING_FAILED:
                    observe(NoResponseStatus.NOT_SENT, finished_at - started_at, request_body_size)

    def _read_clock(self) -> int | _ClockUnavailable:
        try:
            timestamp = self._monotonic_ns()
        except Exception:
            self._observation_failed()
            return _ClockUnavailable.READING_FAILED
        if type(timestamp) is not int:
            self._observation_failed()
            return _ClockUnavailable.READING_FAILED
        return timestamp
