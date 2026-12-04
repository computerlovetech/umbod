from collections.abc import Callable

import httpx
import pytest
from fastapi import APIRouter, FastAPI, Request, Response
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive, Scope, Send

from tests.support.access_logging import MemoryAccessLogSink
from umbod.core.access_logging import AccessLogTransformation, AccessObservation
from umbod.core.access_logging.adapters.asgi import AccessLogMiddleware
from umbod.core.access_logging.adapters.routing import DispatchRoute, RegisteredRouteTemplates, select_access_route
from umbod.core.access_logging.models import NoResponseStatus


def _clock() -> Callable[[], int]:
    timestamps = iter((1_000_000, 8_000_000))
    return timestamps.__next__


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "expected_status", "expected_method", "expected_route"),
    [
        ("GET", "/api/me/files/private-file", 404, "GET", "/api/me/files/{file_id}"),
        ("PATCH", "/api/me/files/private-file", 405, "PATCH", "/api/me/files/{file_id}"),
        ("GET", "/api/me/files/private-file/", 307, "GET", "unmatched"),
        ("GET", "/api/me/docs", 200, "GET", "/api/me/docs"),
        ("GET", "/api/me/openapi.json", 200, "GET", "/api/me/openapi.json"),
        ("PRIVATE-METHOD", "/api/me/private-path", 404, "OTHER", "unmatched"),
    ],
)
async def test_records_only_trusted_registered_route_details(
    access_records: MemoryAccessLogSink, method: str, path: str,
    expected_status: int, expected_method: str, expected_route: str,
) -> None:
    files = APIRouter(prefix="/files")

    @files.get("/{file_id}")
    async def missing_file(request: Request) -> Response:
        assert await request.body() == b"private-body"
        return Response(status_code=404, content="private-content")

    personal = FastAPI()
    personal.include_router(files)
    app = FastAPI()
    app.mount("/api/me", personal)
    observed = AccessLogMiddleware(app, AccessLogTransformation(access_records), RegisteredRouteTemplates(app.routes), _clock())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(observed, client=("192.0.2.1", 12345)), base_url="http://localhost",
    ) as client:
        response = await client.request(
            method, f"{path}?code=private-token", content=b"private-body",
            headers={"X-Forwarded-Prefix": "/private-prefix", "Authorization": "Bearer private-token"},
        )

    assert response.status_code == expected_status
    (record,) = access_records.records
    assert record.model_dump(mode="json") == {
        "method": expected_method, "route_template": expected_route,
        "status_code": expected_status, "duration_ms": 7.0, "client_disconnect_observed": False,
    }


@pytest.mark.asyncio
async def test_dispatch_label_survives_scope_rewrite_without_using_raw_path(access_records: MemoryAccessLogSink) -> None:
    transport_app = FastAPI()

    @transport_app.post("/mcp")
    async def mcp_response() -> Response:
        return Response(status_code=202)

    async def proxy(scope: Scope, receive: Receive, send: Send) -> None:
        rewritten_scope = {**scope, "path": "/mcp"}
        select_access_route(rewritten_scope, DispatchRoute.MCP_PROXY)
        await transport_app(rewritten_scope, receive, send)

    observed = AccessLogMiddleware(proxy, AccessLogTransformation(access_records), RegisteredRouteTemplates([]), _clock())

    async with httpx.AsyncClient(transport=httpx.ASGITransport(observed), base_url="http://localhost") as client:
        response = await client.post("/mcp/proxies/private-slug/subpath?code=private-token")

    assert response.status_code == 202
    (record,) = access_records.records
    assert record.route_template == "/mcp/proxies/{proxy}"


@pytest.mark.asyncio
async def test_disconnect_before_response_does_not_invent_a_status_or_hide_the_exception(
    access_records: MemoryAccessLogSink,
) -> None:
    original_error = ClientDisconnect()

    async def request_body_reader(scope: Scope, receive: Receive, send: Send) -> None:
        assert await receive() == {"type": "http.disconnect"}
        raise original_error

    async def receive_disconnect() -> Message:
        return {"type": "http.disconnect"}

    async def no_response(message: Message) -> None:
        pytest.fail("The disconnected request must not send a response")

    observed = AccessLogMiddleware(request_body_reader, AccessLogTransformation(access_records), RegisteredRouteTemplates([]), _clock())

    with pytest.raises(ClientDisconnect) as failure:
        await observed({"type": "http", "method": "POST"}, receive_disconnect, no_response)

    assert failure.value is original_error
    (record,) = access_records.records
    assert record.status_code is NoResponseStatus.NOT_SENT
    assert record.client_disconnect_observed is True
    assert record.duration_ms == 7.0


@pytest.mark.asyncio
async def test_disconnect_while_reading_a_matched_request_retains_its_template(
    access_records: MemoryAccessLogSink,
) -> None:
    app = FastAPI()

    @app.post("/uploads/{upload_id}")
    async def upload(request: Request) -> Response:
        await request.body()
        return Response(status_code=201)

    async def receive_disconnect() -> Message:
        return {"type": "http.disconnect"}

    async def accept_response(message: Message) -> None:
        pass

    observed = AccessLogMiddleware(app, AccessLogTransformation(access_records), RegisteredRouteTemplates(app.routes), _clock())
    scope: Scope = {
        "type": "http", "method": "POST", "path": "/uploads/private-upload",
        "query_string": b"private-query", "headers": [],
    }

    with pytest.raises(ClientDisconnect):
        await observed(scope, receive_disconnect, accept_response)

    (record,) = access_records.records
    assert record.route_template == "/uploads/{upload_id}"
    assert record.client_disconnect_observed is True
    assert record.status_code == 500


@pytest.mark.asyncio
async def test_stream_is_logged_at_headers_and_not_logged_again_when_closed(access_records: MemoryAccessLogSink) -> None:
    async def stream(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        assert len(access_records.records) == 1
        await send({"type": "http.response.body", "body": b"private-event", "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    observed = AccessLogMiddleware(stream, AccessLogTransformation(access_records), RegisteredRouteTemplates([]), _clock())

    async with httpx.AsyncClient(transport=httpx.ASGITransport(observed), base_url="http://localhost") as client:
        response = await client.get("/mcp")

    assert response.content == b"private-event"
    (record,) = access_records.records
    assert record.status_code == 200
    assert record.duration_ms == 7.0


@pytest.mark.asyncio
@pytest.mark.parametrize("response_started", [False, True])
async def test_failed_access_clock_cannot_replace_the_original_request_error(
    access_records: MemoryAccessLogSink, response_started: bool,
) -> None:
    original_error = RuntimeError("Original request error")
    timestamps = iter((1_000_000,))

    def failing_clock() -> int:
        return next(timestamps)

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        if response_started:
            await send({"type": "http.response.start", "status": 200, "headers": []})
        raise original_error

    async def unused_receive() -> Message:
        pytest.fail("The observer must not read the request body")

    async def failed_send(message: Message) -> None:
        raise original_error

    observed = AccessLogMiddleware(application, AccessLogTransformation(access_records), RegisteredRouteTemplates([]), failing_clock)

    with pytest.raises(RuntimeError) as failure:
        await observed({"type": "http", "method": "GET"}, unused_receive, failed_send)

    assert failure.value is original_error
    assert access_records.records == []


@pytest.mark.asyncio
async def test_responding_is_unaffected_when_the_access_observer_fails() -> None:
    class UnavailableObserver:
        def observe(self, observation: AccessObservation) -> None:
            raise RuntimeError("Private failure details")

    app = FastAPI()

    @app.get("/ready")
    async def ready() -> Response:
        return Response(content="ok", status_code=200)

    observed = AccessLogMiddleware(app, UnavailableObserver(), RegisteredRouteTemplates(app.routes), _clock())

    async with httpx.AsyncClient(transport=httpx.ASGITransport(observed), base_url="http://localhost") as client:
        response = await client.get("/ready")

    assert (response.status_code, response.text) == (200, "ok")
