from __future__ import annotations

import json
import logging
import math
import re
import sys
import time
from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass
from enum import Enum, StrEnum
from itertools import islice
from os import environ
from types import MappingProxyType
from typing import Any, TypedDict, Unpack

from umbod.core.invocation.failure_evidence import InvocationFailureOrigin, exception_evidence
from umbod.core.diagnostics import (
    ApplicationFailure, ApplicationFailureKind, CorrelatedFailureContext,
    SignalFailureContext, capture_application_failure,
)
from umbod.core.signals import Signal
from umbod.core.telemetry.models import TelemetryExport
from umbod.http_metadata import current_http_request_id
from umbod.tracing import configure_tracing, current_trace
from umbod.log_adapters import HandledLog, StructuredLogAdapter, UnrecognizedLog
from umbod.log_privacy import is_credential_key, protected_log_body, safe_log_text

_SEVERITY_NUMBERS: Mapping[str, int] = {
    "DEBUG": 5,
    "INFO": 9,
    "WARNING": 13,
    "ERROR": 17,
    "CRITICAL": 21,
}
_FRAMEWORK_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "fastmcp", "mcp")
_UVICORN_LIFECYCLE_BODIES: Mapping[str, str] = {
    "Started server process [%d]": "Uvicorn server process started",
    "Shutting down": "Uvicorn server shutting down",
    "Finished server process [%d]": "Uvicorn server process finished",
}
COLLECTOR_OUTAGE_LOGGER = "umbod.telemetry.outage"
HTTP_ACCESS_LOGGER = "umbod.http.access"
_APPLICATION_FAILURE_LOGGER = "umbod.application.failure"
_HANDLER_MARKER = "_umbod_otel_stdout_handler"
_STANDARD_LOG_RECORD_KEYS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
) | {"message", "asctime", "structured_attributes", "trace_id", "span_id", "_umbod_stdout_delivery", "_umbod_telemetry_export"}


class LogSeverity(Enum):
    DEBUG = logging.DEBUG
    INFO = logging.INFO
    WARNING = logging.WARNING
    ERROR = logging.ERROR
    CRITICAL = logging.CRITICAL


class LogAttribute(Enum):
    NULL = "null"


StructuredAttributeValue = str | bool | int | float | LogAttribute
_EVENT_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")
_REQUEST_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
_RESERVED_ATTRIBUTES = frozenset({
    "event.name", "request.id", "logger.name", "trace_id", "span_id", "structured_attributes",
    "logging.metadata.omitted", "_umbod_stdout_delivery", "_umbod_telemetry_export",
})


@dataclass(frozen=True)
class StructuredLogRecord:
    body: str
    severity: LogSeverity
    event_name: str
    attributes: Mapping[str, StructuredAttributeValue]
    trace_id: str | None = None
    span_id: str | None = None
    request_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.severity, LogSeverity):
            raise TypeError("Structured log severity must be a LogSeverity")
        if not _is_event_name(self.event_name):
            raise ValueError("Structured logs require a machine event name")
        if self.trace_id is None and self.span_id is None and (active := current_trace()) is not None:
            object.__setattr__(self, "trace_id", active.trace_id)
            object.__setattr__(self, "span_id", active.span_id)
        candidate = self.request_id if self.request_id is not None else current_http_request_id()
        request_id = candidate if _is_request_id(candidate) else None
        object.__setattr__(self, "request_id", request_id)
        object.__setattr__(self, "attributes", _snapshot_attributes(self.attributes, request_id is not None))


class StdoutLogDeliveryError(RuntimeError):
    pass


@dataclass
class _StdoutLogDelivery:
    completed: bool


class _LogDetailProfile(StrEnum):
    STANDARD = "standard"
    CONCISE = "concise"
    RAW = "raw"


class _AdaptedLogRecord(logging.LogRecord):
    pass


def _is_application_logger(name: str) -> bool:
    return name == "umbod" or name.startswith("umbod.")


def _correlate_application_output(record: logging.LogRecord) -> logging.LogRecord:
    if not _is_application_logger(record.name) or "structured_attributes" in vars(record):
        return record
    active = current_trace()
    request_id = current_http_request_id()
    if active is None and request_id is None:
        return record
    projected = copy(record)
    if active and "trace_id" not in vars(record) and "span_id" not in vars(record):
        projected.trace_id = active.trace_id
        projected.span_id = active.span_id
    if request_id is not None:
        projected.structured_attributes = {"request.id": request_id}
    return projected


class _StructuredLogOutput(logging.Filter):
    def __init__(self, adapters: Mapping[str, StructuredLogAdapter], minimum_level: int, output_level: int) -> None:
        super().__init__()
        self._adapters = dict(adapters)
        self._minimum_level = minimum_level
        self._output_level = output_level
        for name in self._adapters:
            if not name or name == "root" or name == "umbod" or name.startswith("umbod."):
                raise ValueError("Log adapters require an external logger name")

    def filter(self, record: logging.LogRecord) -> bool | logging.LogRecord:
        if record.name not in self._adapters:
            return _correlate_application_output(record) if record.levelno >= self._output_level else False
        try:
            event = self._adapters[record.name](copy(record))
        except Exception:
            event = UnrecognizedLog.OMIT
        if event is HandledLog.ALREADY_REPORTED:
            return False
        if isinstance(event, StructuredLogRecord):
            projected = _AdaptedLogRecord(
                record.name, event.severity.value, "", 0, event.body, (), record.exc_info,
            )
            projected.__dict__.update(_record_extras(event))
        else:
            projected = logging.LogRecord(
                record.name, record.levelno, "", 0, "Log message omitted", (), record.exc_info,
            )
        if projected.levelno < self._minimum_level:
            return False
        projected.created = record.created
        return projected


class _WarningPromotion(logging.Filter):
    def __init__(self, original_level: int) -> None:
        super().__init__()
        self.original_level = original_level

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.WARNING:
            return True
        if record.levelno == logging.INFO:
            for handler in logging.getLogger().handlers:
                if isinstance(handler, _StdoutLogHandler):
                    handler.handle(record)
        return False


def configure_warning_promotion(logger_name: str, level: str) -> None:
    source = logging.getLogger(logger_name)
    promote = logging.getLevelNamesMapping().get(level.upper()) == logging.WARNING
    for existing in source.filters:
        if isinstance(existing, _WarningPromotion):
            if not promote:
                source.setLevel(existing.original_level)
                source.removeFilter(existing)
            return
    if promote:
        source.filters = [_WarningPromotion(source.level), *source.filters]
        source.setLevel(logging.INFO)


class _ConciseDiscoveryOutput(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool | logging.LogRecord:
        if record.name != _APPLICATION_FAILURE_LOGGER:
            return True
        attributes = getattr(record, "structured_attributes", None)
        if not _is_discovery_with_stacktrace(attributes):
            return True
        projected = copy(record)
        projected.structured_attributes = {key: value for key, value in attributes.items() if key != "exception.stacktrace"}
        return projected


def _is_discovery_with_stacktrace(attributes: object) -> bool:
    _, component, operation, _ = ApplicationFailureKind.DOWNSTREAM_DISCOVERY.value
    return (
        type(attributes) is dict
        and attributes.get("event.name") == "application.failure"
        and attributes.get("component") == component
        and attributes.get("operation") == operation
        and "exception.stacktrace" in attributes
    )


def _configured_detail_profile() -> _LogDetailProfile:
    value = environ.get("UMBOD_LOG_DETAIL_PROFILE", _LogDetailProfile.STANDARD)
    try:
        return _LogDetailProfile(value)
    except ValueError:
        raise ValueError("UMBOD_LOG_DETAIL_PROFILE must be standard, concise, or raw") from None


class _StdoutLogHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        delivery = getattr(record, "_umbod_stdout_delivery", None)
        if isinstance(delivery, _StdoutLogDelivery):
            delivery.completed = True

    def handleError(self, record: logging.LogRecord) -> None:
        if record.name == HTTP_ACCESS_LOGGER or isinstance(
            getattr(record, "_umbod_stdout_delivery", None), _StdoutLogDelivery,
        ):
            raise StdoutLogDeliveryError("Stdout logging failed") from None
        if record.name == COLLECTOR_OUTAGE_LOGGER:
            sys.stderr.write(self.format(record) + self.terminator)
            sys.stderr.flush()
            return
        sys.stderr.write("Logging delivery failed\n")


class OpenTelemetryJsonFormatter(logging.Formatter):
    def __init__(self, service_name: str) -> None:
        super().__init__()
        self._service_name = service_name

    def _body(self, record: logging.LogRecord, trusted: bool) -> str:
        if trusted and type(record.msg) is str and not record.args:
            return _normalize_value(record.msg)
        return "Log message omitted"

    def format(self, record: logging.LogRecord) -> str:
        severity_text = record.levelname.upper()
        trusted = isinstance(record, _AdaptedLogRecord) or _is_application_logger(record.name)
        attributes = {
            "logger.name": _normalize_value(record.name),
            **_normalize_mapping(
                {
                    key: value
                    for key, value in record.__dict__.items()
                    if trusted and key not in _STANDARD_LOG_RECORD_KEYS
                }
            ),
            **_normalize_mapping(getattr(record, "structured_attributes", {}) if trusted else {}),
        }
        export = getattr(record, "_umbod_telemetry_export", None)
        if record.name == "umbod.structured" and isinstance(export, TelemetryExport):
            serialized_export = export.model_dump(mode="json")
            attributes["telemetry.signal"] = serialized_export["signal"]
            attributes["telemetry.payload"] = serialized_export["payload"]
        attributes.pop("exception.message", None)
        if record.exc_info is not None and isinstance(record.exc_info[1], BaseException):
            evidence = exception_evidence(record.exc_info[1], InvocationFailureOrigin.INTERNAL)
            attributes.update({
                "exception.type": _normalize_value(evidence.exception_type),
                "exception.stacktrace": _bounded_stacktrace(evidence.stacktrace),
            })
        payload: dict[str, Any] = {
            "timestamp": int(record.created * 1_000_000_000),
            "observed_timestamp": time.time_ns(),
            "severity_text": severity_text,
            "severity_number": _SEVERITY_NUMBERS.get(severity_text, record.levelno),
            "body": safe_log_text(self._body(record, trusted)),
            "attributes": attributes,
            "resource": {"service.name": self._service_name},
        }
        trace_id = getattr(record, "trace_id", None)
        span_id = getattr(record, "span_id", None)
        if trusted and type(trace_id) is str:
            payload["trace_id"] = _normalize_value(trace_id)
        if trusted and type(span_id) is str:
            payload["span_id"] = _normalize_value(span_id)
        return json.dumps(payload, separators=(",", ":"), sort_keys=True)


class ServerLogJsonFormatter(OpenTelemetryJsonFormatter):
    def __init__(self, service_name: str, *, debug_enabled: bool, raw_messages: bool) -> None:
        super().__init__(service_name)
        self._debug_enabled = debug_enabled
        self._raw_messages = raw_messages

    def _body(self, record: logging.LogRecord, trusted: bool) -> str:
        if isinstance(record, _AdaptedLogRecord):
            return super()._body(record, trusted)
        protected = protected_log_body(record)
        if protected is not None:
            return protected
        if self._raw_messages:
            return record.getMessage()
        if self._debug_enabled and record.name == "uvicorn.error" and type(record.msg) is str:
            if record.msg in _UVICORN_LIFECYCLE_BODIES:
                return _UVICORN_LIFECYCLE_BODIES[record.msg]
        return super()._body(record, trusted)


class LoggingOptions(TypedDict, total=False):
    adapters: Mapping[str, StructuredLogAdapter]


def configure_logging(service_name: str, level: str, **options: Unpack[LoggingOptions]) -> None:
    _configure_logging(service_name, level, options, access_logger_propagates=True, enforce_output_level=False)


def configure_server_logging(service_name: str, level: str, **options: Unpack[LoggingOptions]) -> None:
    _configure_logging(service_name, level, options, access_logger_propagates=False, enforce_output_level=False)


def configure_local_server_logging(service_name: str, level: str, **options: Unpack[LoggingOptions]) -> None:
    _configure_logging(service_name, level, options, access_logger_propagates=False, enforce_output_level=True)


def _configure_logging(
    service_name: str, level: str, options: LoggingOptions, *, access_logger_propagates: bool, enforce_output_level: bool,
) -> None:
    minimum_level = logging.getLevelNamesMapping().get(level.upper())
    if minimum_level is None:
        raise ValueError(f"Unknown level: {level!r}")
    projection = _StructuredLogOutput(
        options.get("adapters", {}), minimum_level, minimum_level if enforce_output_level else logging.NOTSET,
    )
    detail_profile = _configured_detail_profile()
    formatter = ServerLogJsonFormatter(
        service_name,
        debug_enabled=level.upper() == "DEBUG",
        raw_messages=detail_profile is _LogDetailProfile.RAW,
    )
    root = logging.getLogger()
    owned_handlers = [handler for handler in root.handlers if getattr(handler, _HANDLER_MARKER, False)]
    handler = owned_handlers[0] if owned_handlers else _StdoutLogHandler(sys.stdout)
    setattr(handler, _HANDLER_MARKER, True)
    _configure_output_projection(handler, detail_profile, projection)
    handler.setFormatter(formatter)
    if not owned_handlers:
        root.addHandler(handler)
    for duplicate in owned_handlers[1:]:
        root.removeHandler(duplicate)
    root.setLevel(level.upper())
    for logger_name in _FRAMEWORK_LOGGERS:
        framework_logger = logging.getLogger(logger_name)
        framework_logger.handlers.clear()
        framework_logger.propagate = logger_name != "uvicorn.access" or access_logger_propagates
    configure_tracing(service_name)


def _configure_output_projection(
    handler: logging.Handler, profile: _LogDetailProfile, projection: _StructuredLogOutput,
) -> None:
    filters = [
        item for item in handler.filters if not isinstance(item, (_ConciseDiscoveryOutput, _StructuredLogOutput))
    ]
    filters.append(projection)
    if profile is _LogDetailProfile.CONCISE:
        filters.append(_ConciseDiscoveryOutput())
    handler.filters = filters


class ApplicationFailureLoggingReceiver:
    def __call__(self, event: ApplicationFailure) -> None:
        attributes: dict[str, StructuredAttributeValue] = dict(event.attributes)
        attributes.pop("event.name", None)
        correlation = event.correlation
        record = StructuredLogRecord(
            body=event.kind.value[0],
            severity=LogSeverity.WARNING if _is_expected_application_failure(event) else LogSeverity.ERROR,
            event_name="application.failure",
            attributes=attributes,
            trace_id=correlation.trace_id if isinstance(correlation, CorrelatedFailureContext) else None,
            span_id=correlation.span_id if isinstance(correlation, CorrelatedFailureContext) else None,
            request_id=current_http_request_id(),
        )
        _emit_structured_record(record, _APPLICATION_FAILURE_LOGGER)


def _is_expected_application_failure(event: ApplicationFailure) -> bool:
    match event.kind:
        case ApplicationFailureKind.PERSONAL_TRANSPORT_CLEANUP:
            return dict(event.attributes).get("cleanup.reason") == "timeout"
        case ApplicationFailureKind.PERSONAL_OAUTH:
            return dict(event.attributes).get("oauth.reason") != "unexpected_failure"
        case (
            ApplicationFailureKind.DOWNSTREAM_DISCOVERY
            | ApplicationFailureKind.DOWNSTREAM_CAPABILITY_COLLISION
            | ApplicationFailureKind.FAVICON_DISCOVERY_STRATEGY
        ):
            return True
        case _:
            return False


class LoggingSignalFailureHandler:
    def handles(self, receiver_name: str, error: Exception) -> None:
        event = capture_application_failure(
            ApplicationFailureKind.SIGNAL_RECEIVER, error, SignalFailureContext(receiver_name),
        )
        ApplicationFailureLoggingReceiver()(event)


def create_application_failure_signal() -> Signal[ApplicationFailure]:
    signal = Signal[ApplicationFailure](LoggingSignalFailureHandler())
    signal.connect("application.failure.logging", ApplicationFailureLoggingReceiver())
    return signal


def flush_logging() -> None:
    root = logging.getLogger()
    for handler in root.handlers:
        if getattr(handler, _HANDLER_MARKER, False):
            handler.flush()


def emit_structured_record(structured_record: StructuredLogRecord) -> None:
    _emit_structured_record(structured_record, "umbod.structured")


def emit_access_log_record(structured_record: StructuredLogRecord) -> None:
    _emit_structured_record(structured_record, HTTP_ACCESS_LOGGER)


def _emit_structured_record(structured_record: StructuredLogRecord, logger_name: str) -> None:
    logging.getLogger(logger_name).log(
        structured_record.severity.value, structured_record.body, extra=_record_extras(structured_record),
    )


def emit_telemetry_export_to_stdout(batch: TelemetryExport) -> None:
    delivery = _StdoutLogDelivery(completed=False)
    target = logging.getLogger("umbod.structured")
    target.info(
        "Telemetry export received",
        extra={
            "structured_attributes": {"event.name": "umbod.telemetry.export"},
            "_umbod_telemetry_export": batch,
            "_umbod_stdout_delivery": delivery,
        },
    )
    if not delivery.completed:
        raise StdoutLogDeliveryError("Stdout logging is unavailable")


def format_structured_record(
    service_name: str, structured_record: StructuredLogRecord
) -> str:
    record = logging.LogRecord(
        "umbod.structured", structured_record.severity.value, "", 0, structured_record.body, (), None,
    )
    record.__dict__.update(_record_extras(structured_record))
    return OpenTelemetryJsonFormatter(service_name).format(record)


def _record_extras(record: StructuredLogRecord) -> dict[str, Any]:
    attributes: dict[str, StructuredAttributeValue | None] = {"event.name": record.event_name}
    if record.request_id is not None:
        attributes["request.id"] = record.request_id
    for key, value in record.attributes.items():
        attributes[key] = None if value is LogAttribute.NULL else value
    return {"structured_attributes": attributes, "trace_id": record.trace_id, "span_id": record.span_id}


_MAX_METADATA_DEPTH = 6
_MAX_METADATA_ITEMS = 64
_MAX_METADATA_NODES = 512
_MAX_METADATA_TEXT = 4096
_MAX_METADATA_KEY_TEXT = 128
_OMITTED = "[omitted]"


def _is_event_name(value: object) -> bool:
    return type(value) is str and len(value) <= _MAX_METADATA_KEY_TEXT and _EVENT_NAME_PATTERN.fullmatch(value) is not None


def _is_request_id(value: object) -> bool:
    return type(value) is str and _REQUEST_ID_PATTERN.fullmatch(value) is not None


def _snapshot_attributes(
    attributes: Mapping[str, StructuredAttributeValue], has_request_id: bool,
) -> Mapping[str, StructuredAttributeValue]:
    limit = _MAX_METADATA_ITEMS - 1 - int(has_request_id)
    snapshot: dict[str, StructuredAttributeValue] = {}
    for key, value in islice(attributes.items(), limit):
        if isinstance(key, StrEnum):
            key = str.__str__(key)
        if type(key) is str and 0 < len(key) <= _MAX_METADATA_KEY_TEXT and key not in _RESERVED_ATTRIBUTES:
            snapshot[key] = _normalize_attribute(key, value)
    if len(attributes) > len(snapshot):
        if len(snapshot) == limit:
            snapshot.popitem()
        snapshot["logging.metadata.omitted"] = True
    return MappingProxyType(snapshot)


def _normalize_attribute(key: str, value: object) -> StructuredAttributeValue:
    if value is LogAttribute.NULL:
        return LogAttribute.NULL
    if type(value) is str and key == "exception.stacktrace":
        return _bounded_stacktrace(value)
    if type(value) in (str, bool, int, float) or isinstance(value, StrEnum):
        return _normalize_value(value)
    return _OMITTED


def _bounded_stacktrace(stacktrace: str) -> str:
    if len(stacktrace) <= _MAX_METADATA_TEXT:
        return stacktrace
    return stacktrace[:_MAX_METADATA_TEXT - 32] + "\n[stacktrace truncated]"


def _normalize_mapping(values: Any) -> dict[str, Any]:
    if type(values) is dict and type(values.get("exception.stacktrace")) is str:
        values = {**values, "exception.stacktrace": _bounded_stacktrace(values["exception.stacktrace"])}
    normalized = _normalize_value(values)
    return normalized if type(normalized) is dict else {}


def _normalize_value(value: Any) -> Any:
    return _normalize_bounded_value(value, 0, [_MAX_METADATA_NODES])


def _normalize_bounded_value(value: Any, depth: int, budget: list[int]) -> Any:
    budget[0] -= 1
    if budget[0] < 0 or depth > _MAX_METADATA_DEPTH:
        return _OMITTED
    if isinstance(value, StrEnum):
        value = str.__str__(value)
    if value is None or type(value) in (bool, int):
        return value if type(value) is not int or value.bit_length() <= 256 else _OMITTED
    if type(value) is float:
        return value if math.isfinite(value) else _OMITTED
    if type(value) is str:
        return safe_log_text(value) if len(value) <= _MAX_METADATA_TEXT else _OMITTED
    if type(value) is dict:
        return _normalize_bounded_mapping(value, depth, budget)
    if type(value) in (list, tuple):
        return _normalize_bounded_sequence(value, depth, budget)
    return _OMITTED


def _normalize_bounded_mapping(value: dict[Any, Any], depth: int, budget: list[int]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, item in islice(value.items(), _MAX_METADATA_ITEMS):
        if isinstance(key, StrEnum):
            key = str.__str__(key)
        if type(key) is str and len(key) <= _MAX_METADATA_KEY_TEXT and not is_credential_key(key):
            result[safe_log_text(key)] = _normalize_bounded_value(item, depth + 1, budget)
        if budget[0] <= 0:
            break
    if len(value) > len(result):
        result["logging.metadata.omitted"] = True
    return result


def _normalize_bounded_sequence(value: list[Any] | tuple[Any, ...], depth: int, budget: list[int]) -> list[Any]:
    result: list[Any] = []
    for item in islice(value, _MAX_METADATA_ITEMS):
        result.append(_normalize_bounded_value(item, depth + 1, budget))
        if budget[0] <= 0:
            break
    if len(value) > len(result):
        result.append(_OMITTED)
    return result
