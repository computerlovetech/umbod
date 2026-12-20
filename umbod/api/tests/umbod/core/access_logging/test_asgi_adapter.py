import asyncio
import json
from collections.abc import Callable
from unittest.mock import Mock

import httpx2
import pytest
from fastapi import APIRouter, FastAPI, Request, Response
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive, Scope, Send

from tests.support.access_logging import MemoryAccessLogSink
from umbod.core.access_logging import AccessLogTransformation, AccessObservation
from umbod.core.access_logging.adapters.asgi import AccessLogMiddleware
from umbod.core.access_logging.adapters.routing import DispatchRoute, RegisteredRouteTemplates, select_access_route
from umbod.core.access_logging.adapters.stdout import StdoutAccessLogSink
from umbod.core.access_logging.models import NoRequestBodySize, NoResponseStatus
from umbod.logging import OpenTelemetryJsonFormatter


def _clock() -> Callable[[], int]:
    timestamps = iter((1_000_000, 8_000_000))
    return timestamps.__next__


def _ignore_observation_failure() -> None:
    pytest.fail("Expected observation to succeed")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "expected_status", "expected_method", "expected_route", "expected_size"),
    [
        ("GET", "/api/me/files/private-file", 404, "GET", "/api/me/files/{file_id}", 12),
        ("PATCH", "/api/me/files/private-file", 405, "PATCH", "/api/me/files/{file_id}", "not_observed"),
        ("GET", "/api/me/files/private-file/", 307, "GET", "unmatched", "not_observed"),
        ("GET", "/api/me/docs", 200, "GET", "/api/me/docs", "not_observed"),
        ("GET", "/api/me/openapi.json", 200, "GET", "/api/me/openapi.json", "not_observed"),
        ("PRIVATE-METHOD", "/api/me/private-path", 404, "OTHER", "unmatched", "not_observed"),
    ],
)
async def test_records_only_trusted_registered_route_details(
    access_records: MemoryAccessLogSink, method: str, path: str,
    expected_status: int, expected_method: str, expected_route: str, expected_size: int | str,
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
    observed = AccessLogMiddleware(app, AccessLogTransformation(access_records), RegisteredRouteTemplates(app.routes), _clock(), _ignore_observation_failure)

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(observed, client=("192.0.2.1", 12345)), base_url="http://localhost",
    ) as client:
        response = await client.request(
            method, f"{path}?code=private-token", content=b"private-body",
            headers={"X-Forwarded-Prefix": "/private-prefix", "Authorization": "Bearer private-token"},
        )

    assert response.status_code == expected_status
    (record,) = access_records.records
    assert record.model_dump(mode="json") == {
        "correlation": record.correlation.model_dump(mode="json"),
        "method": expected_method, "route_template": expected_route,
        "status_code": expected_status, "duration_ms": 7.0, "client_disconnect_observed": False,
        "request_body_size": expected_size,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chunks", "chunks_read_before_response", "expected_size_attributes"),
    [
        ((b"private", b"-body"), 2, {"http.request.body.size": 12}),
        ((b"",), 1, {"http.request.body.size": 0}),
        ((b"private", b"-body"), 1, {}),
        ((b"private-body",), 0, {}),
    ],
    ids=["complete", "empty", "partial", "unread"],
)
async def test_logs_body_bytes_only_when_complete_before_response_start(
    caplog: pytest.LogCaptureFixture,
    chunks: tuple[bytes, ...],
    chunks_read_before_response: int,
    expected_size_attributes: dict[str, int],
) -> None:
    messages = iter(chunks)
    remaining = len(chunks)

    async def receive_chunk() -> Message:
        nonlocal remaining
        body = next(messages)
        remaining -= 1
        return {"type": "http.request", "body": body, "more_body": remaining > 0}

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        for chunk in chunks[:chunks_read_before_response]:
            assert (await receive())["body"] == chunk
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for chunk in chunks[chunks_read_before_response:]:
            assert (await receive())["body"] == chunk
        await send({"type": "http.response.body"})

    async def accept_response(message: Message) -> None:
        pass

    observed = AccessLogMiddleware(application, AccessLogTransformation(StdoutAccessLogSink()), RegisteredRouteTemplates([]), _clock(), _ignore_observation_failure)
    scope: Scope = {"type": "http", "method": "POST", "headers": [(b"content-length", b"999")]}

    with caplog.at_level("INFO", logger="umbod.http.access"):
        await observed(scope, receive_chunk, accept_response)

    (record,) = caplog.records
    serialized = OpenTelemetryJsonFormatter("umbod").format(record)
    attributes = json.loads(serialized)["attributes"]
    assert {key: value for key, value in attributes.items() if key.startswith("http.request.body.")} == expected_size_attributes
    assert "private" not in serialized


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_chunk", [
    {"body": "private-body", "more_body": True},
    {"body": b"private-body", "more_body": "invalid"},
])
async def test_malformed_body_chunk_is_forwarded_without_recording_a_partial_size(
    access_records: MemoryAccessLogSink, invalid_chunk: Message,
) -> None:
    malformed_message: Message = {"type": "http.request", **invalid_chunk}
    final_message: Message = {"type": "http.request", "body": b"private-final-chunk"}
    messages = iter((malformed_message, final_message))

    async def receive_chunk() -> Message:
        return next(messages)

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        assert await receive() is malformed_message
        assert await receive() is final_message
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def accept_response(message: Message) -> None:
        pass

    observation_failed = Mock()
    observed = AccessLogMiddleware(
        application, AccessLogTransformation(access_records), RegisteredRouteTemplates([]), _clock(), observation_failed,
    )
    await observed({"type": "http", "method": "POST"}, receive_chunk, accept_response)

    (record,) = access_records.records
    assert record.request_body_size is NoRequestBodySize.NOT_OBSERVED
    observation_failed.assert_called_once_with()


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

    observed = AccessLogMiddleware(proxy, AccessLogTransformation(access_records), RegisteredRouteTemplates([]), _clock(), _ignore_observation_failure)

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(observed), base_url="http://localhost") as client:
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

    observed = AccessLogMiddleware(request_body_reader, AccessLogTransformation(access_records), RegisteredRouteTemplates([]), _clock(), _ignore_observation_failure)

    with pytest.raises(ClientDisconnect) as failure:
        await observed({"type": "http", "method": "POST"}, receive_disconnect, no_response)

    assert failure.value is original_error
    (record,) = access_records.records
    assert record.status_code is NoResponseStatus.NOT_SENT
    assert record.request_body_size is NoRequestBodySize.NOT_OBSERVED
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

    observed = AccessLogMiddleware(app, AccessLogTransformation(access_records), RegisteredRouteTemplates(app.routes), _clock(), _ignore_observation_failure)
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

    observed = AccessLogMiddleware(stream, AccessLogTransformation(access_records), RegisteredRouteTemplates([]), _clock(), _ignore_observation_failure)

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(observed), base_url="http://localhost") as client:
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

    observation_failed = Mock()
    observed = AccessLogMiddleware(application, AccessLogTransformation(access_records), RegisteredRouteTemplates([]), failing_clock, observation_failed)

    with pytest.raises(RuntimeError) as failure:
        await observed({"type": "http", "method": "GET"}, unused_receive, failed_send)

    assert failure.value is original_error
    assert access_records.records == []
    assert observation_failed.call_count == (2 if response_started else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("send_error", [OSError, asyncio.CancelledError])
async def test_failed_response_start_is_observed_as_not_sent(
    access_records: MemoryAccessLogSink, send_error: type[BaseException],
) -> None:
    original_error = send_error()

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def unused_receive() -> Message:
        pytest.fail("The observer must not read the request body")

    async def failed_send(message: Message) -> None:
        raise original_error

    timestamps = iter((1_000_000, 8_000_000, 10_000_000))
    observed = AccessLogMiddleware(
        application, AccessLogTransformation(access_records), RegisteredRouteTemplates([]),
        timestamps.__next__, _ignore_observation_failure,
    )

    with pytest.raises(send_error) as failure:
        await observed({"type": "http", "method": "GET"}, unused_receive, failed_send)

    assert failure.value is original_error
    (record,) = access_records.records
    assert record.status_code is NoResponseStatus.NOT_SENT
    assert record.duration_ms == 9.0


@pytest.mark.asyncio
async def test_responding_is_unaffected_when_the_access_observer_fails() -> None:
    class UnavailableObserver:
        def observe(self, observation: AccessObservation) -> None:
            raise RuntimeError("Private failure details")

    app = FastAPI()

    @app.get("/ready")
    async def ready() -> Response:
        return Response(content="ok", status_code=200)

    observation_failed = Mock()
    observed = AccessLogMiddleware(app, UnavailableObserver(), RegisteredRouteTemplates(app.routes), _clock(), observation_failed)

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(observed), base_url="http://localhost") as client:
        response = await client.get("/ready")

    assert (response.status_code, response.text) == (200, "ok")
    observation_failed.assert_called_once_with()
