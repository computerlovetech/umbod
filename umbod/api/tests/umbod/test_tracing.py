import asyncio
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx2
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from umbod.core.access_logging.adapters import create_access_log_delivery, with_access_logging
from umbod.http_metadata import HttpMetadataStarlette, current_http_request_id, http_request_context
from umbod.logging import LogSeverity, OpenTelemetryJsonFormatter, StructuredLogRecord, configure_server_logging, emit_structured_record
from umbod.tracing import client_span, configure_tracing, current_trace, flush_tracing, operation_span, trace_headers


TRACE = "1" * 32
PARENT = "2" * 16
HEADER = f"00-{TRACE}-{PARENT}-01"


@pytest.mark.parametrize("parents", [[], [b"bad"], [b"\xff"], [HEADER.encode()] * 2, [f"00-{TRACE}-{'0' * 16}-01".encode()]])
def test_invalid_or_missing_parent_starts_a_fresh_trace(parents: list[bytes]) -> None:
    with http_request_context({"headers": [(b"traceparent", value) for value in parents]}):
        trace = current_trace()
        assert trace is not None
        assert trace.trace_id != TRACE
        assert trace.trace_id != current_http_request_id()
        assert len(trace.trace_id) == 32
        assert len(trace.span_id) == 16
    assert current_trace() is None
    assert trace_headers() == {}


@pytest.mark.asyncio
async def test_nested_middleware_offload_and_queued_access_share_one_server_span(caplog: pytest.LogCaptureFixture) -> None:
    def log_operation() -> None:
        emit_structured_record(StructuredLogRecord("Operation", LogSeverity.INFO, "test.operation", {}))

    async def endpoint(request: Request) -> Response:
        await asyncio.to_thread(log_operation)
        with operation_span("test.child"):
            log_operation()
        return Response(status_code=204)

    app = HttpMetadataStarlette(routes=[Route("/ok", endpoint)])
    delivery = create_access_log_delivery()
    transport = httpx2.ASGITransport(app=with_access_logging(app, app.routes, delivery))
    with caplog.at_level(logging.INFO, logger="umbod"):
        async with delivery.running(), httpx2.AsyncClient(transport=transport, base_url="http://localhost") as client:
            response = await client.get("/ok", headers={"traceparent": HEADER})
    formatter = OpenTelemetryJsonFormatter("test")
    server, child, access = [json.loads(formatter.format(record)) for record in caplog.records
                             if record.name in {"umbod.structured", "umbod.http.access"}]
    assert access["attributes"]["event.name"] == "umbod.http.access"
    for payload in (server, child, access):
        assert payload["trace_id"] == TRACE
        assert payload["attributes"]["request.id"] == response.headers["X-Request-ID"]
    assert server["span_id"] == access["span_id"] != child["span_id"]
    assert current_trace() is None


@pytest.mark.asyncio
async def test_detached_tasks_do_not_propagate_finished_request_context() -> None:
    finished = asyncio.Event()

    async def detached() -> None:
        await finished.wait()
        assert current_trace() is None
        assert trace_headers() == {}
        with operation_span("background"):
            trace = current_trace()
            assert trace is not None and trace.trace_id != TRACE

    async with asyncio.TaskGroup() as group:
        with http_request_context({"headers": [(b"traceparent", HEADER.encode())]}):
            group.create_task(detached())
        finished.set()


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize("profile", ["concise", "standard", "raw"])
def test_direct_logging_correlates_owned_events_and_protects_exporter_errors(
    profile: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", profile)
    configure_server_logging("test", "INFO")
    with http_request_context({"headers": [(b"traceparent", HEADER.encode())]}) as request_id:
        logging.getLogger("umbod.mcp").info("MCP tools listed")
        logging.getLogger("opentelemetry.exporter").warning("private-response")
    application, exporter = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert application["attributes"]["request.id"] == request_id
    assert application["trace_id"] == TRACE
    assert exporter["body"] == "Log message omitted"
    assert "private-response" not in json.dumps(exporter)


def test_unsampled_trace_does_not_forward_vendor_data_or_baggage() -> None:
    headers = [(b"traceparent", f"00-{TRACE}-{PARENT}-00".encode()), (b"tracestate", b"vendor=private"), (b"baggage", b"secret=value")]
    with http_request_context({"headers": headers}), client_span("http.client"):
        trace = current_trace()
        assert trace is not None
        assert trace_headers() == {"traceparent": f"00-{TRACE}-{trace.span_id}-00"}


@pytest.mark.asyncio
async def test_otlp_export_preserves_parentage_without_exception_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    batches: list[bytes] = []

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            batches.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Collector) as collector:
        thread = Thread(target=collector.serve_forever)
        thread.start()
        try:
            monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", f"http://127.0.0.1:{collector.server_port}/v1/traces")
            monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "Authorization=private-header")
            configure_tracing("test")
            async def fail(request: Request) -> Response:
                with operation_span("mcp.call_tool"), pytest.raises(ValueError, match="private-message"), client_span("http.client"):
                    raise ValueError("private-message")
                return Response(status_code=502)

            app = HttpMetadataStarlette(routes=[Route("/private", fail)])
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://localhost") as client:
                response = await client.get("/private", headers={"traceparent": HEADER})
            assert response.status_code == 502
            assert await asyncio.to_thread(flush_tracing)
        finally:
            monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
            configure_tracing("test")
            collector.shutdown()
            thread.join()
    assert b"private" not in b"".join(batches)
    spans = {span.name: span for batch in batches for resource in ExportTraceServiceRequest.FromString(batch).resource_spans
             for scope in resource.scope_spans for span in scope.spans}
    server, tool, client = spans["http.server"], spans["mcp.call_tool"], spans["http.client"]
    assert {span.trace_id.hex() for span in spans.values()} == {TRACE}
    assert server.kind == Span.SPAN_KIND_SERVER and server.parent_span_id.hex() == PARENT
    assert server.status.code == Status.STATUS_CODE_ERROR
    assert {item.key: item.value.int_value for item in server.attributes} == {"http.response.status_code": 502}
    assert tool.parent_span_id == server.span_id
    assert client.kind == Span.SPAN_KIND_CLIENT and client.parent_span_id == tool.span_id
    assert client.status.code == Status.STATUS_CODE_ERROR
    assert not client.events
