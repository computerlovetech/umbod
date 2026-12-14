from umbod.logging import (
    HTTP_ACCESS_LOGGER, LogAttribute, LogSeverity, StructuredAttributeValue, StructuredLogRecord, emit_access_log_record,
)

from ..models import AccessLogRecord, NoResponseStatus, TracedAccessCorrelation


class StdoutAccessLogSink:
    def write(self, record: AccessLogRecord) -> None:
        attributes: dict[str, StructuredAttributeValue] = {
            "http.request.method": record.method.value,
            "http.route": record.route_template,
            "http.response.status_code": LogAttribute.NULL if record.status_code is NoResponseStatus.NOT_SENT else record.status_code,
            "http.server.duration_ms": record.duration_ms,
            "http.client.disconnect_observed": record.client_disconnect_observed,
        }
        if isinstance(record.request_body_size, int):
            attributes["http.request.body.size"] = record.request_body_size
        trace = record.correlation if isinstance(record.correlation, TracedAccessCorrelation) else None
        emit_access_log_record(StructuredLogRecord(
            request_id=record.correlation.request_id,
            trace_id=trace.trace_id if trace else None, span_id=trace.span_id if trace else None,
            body="HTTP request", severity=LogSeverity.INFO, event_name=HTTP_ACCESS_LOGGER, attributes=attributes,
        ))
