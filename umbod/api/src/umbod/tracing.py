from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from os import environ

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, SpanKind, StatusCode, format_span_id, format_trace_id
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


@dataclass(frozen=True, slots=True)
class TraceIds:
    trace_id: str
    span_id: str


@dataclass(slots=True)
class _Lifetime:
    active: bool


_lifetime: ContextVar[_Lifetime | None] = ContextVar("umbod_span_lifetime", default=None)
_propagator = TraceContextTextMapPropagator()


class _TraceRuntime:
    def __init__(self) -> None:
        self._local = TracerProvider(resource=Resource({"service.name": "umbod"}))
        self.provider = self._local
        self._destination = ("", "")

    def configure(self, service_name: str, endpoint: str) -> None:
        destination = (service_name, endpoint) if endpoint else ("", "")
        if self._destination == destination:
            return
        provider = self._local
        if endpoint:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter(endpoint=endpoint)
            provider = TracerProvider(resource=Resource({"service.name": service_name}))
            provider.add_span_processor(BatchSpanProcessor(exporter))
        previous, self.provider = self.provider, provider
        self._destination = destination
        if previous is not self._local:
            previous.shutdown()


_runtime = _TraceRuntime()


def configure_tracing(service_name: str) -> None:
    disabled = environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true"
    endpoint = "" if disabled else environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    _runtime.configure(service_name, endpoint)


def flush_tracing() -> bool:
    return _runtime.provider.force_flush()


def current_trace() -> TraceIds | None:
    lifetime = _lifetime.get()
    if lifetime is not None and not lifetime.active:
        return None
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return None
    return TraceIds(format_trace_id(context.trace_id), format_span_id(context.span_id))


def trace_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    if current_trace() is not None:
        _propagator.inject(headers)
        headers.pop("tracestate", None)
    return headers


@contextmanager
def _span(name: str, kind: SpanKind, parent: Context) -> Iterator[Span]:
    tracer = _runtime.provider.get_tracer("umbod")
    with tracer.start_as_current_span(
        name, kind=kind, context=parent, record_exception=False, set_status_on_exception=False,
    ) as span:
        lifetime = _Lifetime(active=True)
        token = _lifetime.set(lifetime)
        try:
            yield span
        except BaseException:
            span.set_status(StatusCode.ERROR)
            raise
        finally:
            lifetime.active = False
            _lifetime.reset(token)


def _parent() -> Context:
    return trace.set_span_in_context(trace.get_current_span(), Context()) if current_trace() else Context()


@contextmanager
def operation_span(name: str) -> Iterator[Span]:
    with _span(name, SpanKind.INTERNAL, _parent()) as span:
        yield span


@contextmanager
def client_span(name: str) -> Iterator[Span]:
    with _span(name, SpanKind.CLIENT, _parent()) as span:
        yield span


@contextmanager
def query_span(name: str) -> Iterator[None]:
    if current_trace() is None:
        yield
        return
    with client_span(name):
        yield


def record_http_status(span: Span, status: object, *, server: bool) -> None:
    if type(status) is not int or not 100 <= status <= 599:
        return
    span.set_attribute("http.response.status_code", status)
    if status >= (500 if server else 400):
        span.set_status(StatusCode.ERROR)


@contextmanager
def http_server_span(headers: Sequence[tuple[bytes, bytes]]) -> Iterator[Span]:
    parents = [value for key, value in headers if key.lower() == b"traceparent"]
    parent = Context()
    if len(parents) == 1 and len(parents[0]) <= 512 and parents[0].isascii():
        parent = _propagator.extract({"traceparent": parents[0].decode("ascii")}, context=parent)
    with _span("http.server", SpanKind.SERVER, parent) as span:
        yield span
