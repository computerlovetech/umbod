from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import httpx2
from opentelemetry.trace import INVALID_SPAN, Span

from umbod.tracing import client_span, current_trace, record_http_status, trace_headers


def _signed(request: httpx.Request | httpx2.Request) -> bool:
    scheme = request.headers.get("authorization", "").partition(" ")[0].lower()
    if scheme not in {"", "basic", "bearer"}:
        return True
    if any("signature" in name.lower() for name in request.headers):
        return True
    return any(name.lower() in {"sig", "signature", "x-amz-signature", "x-goog-signature"}
               for name in request.url.params)


@contextmanager
def outbound_trace(request: httpx.Request | httpx2.Request) -> Iterator[Span]:
    if _signed(request):
        yield INVALID_SPAN
        return
    for name in ("traceparent", "tracestate", "baggage"):
        request.headers.pop(name, None)
    if current_trace() is None:
        yield INVALID_SPAN
        return
    with client_span("http.client") as span:
        request.headers.update(trace_headers())
        try:
            yield span
        finally:
            request.headers.pop("traceparent", None)


class TracedMcpHttpClient(httpx2.AsyncClient):
    async def _send_single_request(self, request: httpx2.Request) -> httpx2.Response:
        with outbound_trace(request) as span:
            response = await super()._send_single_request(request)
            record_http_status(span, response.status_code, server=False)
            return response
