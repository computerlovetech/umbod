from collections.abc import Callable
from contextlib import suppress

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..models import AccessMethod, AccessObservation, NoRequestBodySize, NoResponseStatus, RequestBodySize
from ..ports import AccessLogObserver
from .routing import DispatchRoute, RegisteredRouteTemplates


class AccessLogMiddleware:
    def __init__(
        self,
        application: ASGIApp,
        observer: AccessLogObserver,
        routes: RegisteredRouteTemplates,
        monotonic_ns: Callable[[], int],
    ) -> None:
        self._application = application
        self._observer = observer
        self._routes = routes
        self._monotonic_ns = monotonic_ns

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._application(scope, receive, send)
            return

        try:
            started_at = self._monotonic_ns()
        except Exception:
            await self._application(scope, receive, send)
            return

        selection = self._routes.start_request(scope)
        response_started = False
        client_disconnect_observed = False
        disconnect_route = DispatchRoute.UNMATCHED.value
        received_body_bytes = 0
        request_body_size: RequestBodySize = NoRequestBodySize.NOT_OBSERVED

        def observe(status: int | NoResponseStatus, elapsed_ns: int, body_size: RequestBodySize) -> None:
            with suppress(Exception):
                route = self._routes.selected_template(scope, selection)
                self._observer.observe(AccessObservation(
                    method=AccessMethod.from_http_token(scope["method"]),
                    route_template=disconnect_route if route == DispatchRoute.UNMATCHED.value else route,
                    status_code=status,
                    elapsed_ns=elapsed_ns,
                    request_body_size=body_size,
                    client_disconnect_observed=client_disconnect_observed,
                ))

        async def receive_with_observation() -> Message:
            nonlocal client_disconnect_observed, disconnect_route, received_body_bytes, request_body_size
            message = await receive()
            if message["type"] == "http.request" and not response_started:
                received_body_bytes += len(message.get("body", b""))
                if not message.get("more_body", False):
                    request_body_size = received_body_bytes
            elif message["type"] == "http.disconnect" and not (response_started or client_disconnect_observed):
                client_disconnect_observed = True
                disconnect_route = self._routes.selected_template(scope, selection)
            return message

        async def send_with_observation(message: Message) -> None:
            nonlocal response_started
            if message["type"] != "http.response.start" or response_started:
                await send(message)
                return
            try:
                elapsed_ns = self._monotonic_ns() - started_at
                status = message["status"]
            except Exception:
                await send(message)
                response_started = True
                return
            body_size_at_response_start = request_body_size
            await send(message)
            response_started = True
            observe(status, elapsed_ns, body_size_at_response_start)

        try:
            await self._application(scope, receive_with_observation, send_with_observation)
        finally:
            if not response_started:
                with suppress(Exception):
                    observe(NoResponseStatus.NOT_SENT, self._monotonic_ns() - started_at, request_body_size)
