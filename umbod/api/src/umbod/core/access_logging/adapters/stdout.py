import logging

from ..models import AccessLogRecord, NoResponseStatus


class StdoutAccessLogSink:
    def write(self, record: AccessLogRecord) -> None:
        attributes = {
            "event.name": "umbod.http.access",
            "http.request.method": record.method.value,
            "http.route": record.route_template,
            "http.response.status_code": None if record.status_code is NoResponseStatus.NOT_SENT else record.status_code,
            "http.server.duration_ms": record.duration_ms,
            "http.client.disconnect_observed": record.client_disconnect_observed,
        }
        if isinstance(record.request_body_size, int):
            attributes["http.request.body.size"] = record.request_body_size
        logging.getLogger("umbod.http.access").info("HTTP request", extra={"structured_attributes": attributes})
