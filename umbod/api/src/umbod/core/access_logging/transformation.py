from .models import AccessLogRecord, AccessObservation
from .ports import AccessLogSink


class AccessLogTransformation:
    def __init__(self, sink: AccessLogSink) -> None:
        self._sink = sink

    def observe(self, observation: AccessObservation) -> None:
        self._sink.write(
            AccessLogRecord(
                correlation=observation.correlation,
                method=observation.method,
                route_template=observation.route_template,
                status_code=observation.status_code,
                duration_ms=observation.elapsed_ns / 1_000_000,
                request_body_size=observation.request_body_size,
                client_disconnect_observed=observation.client_disconnect_observed,
            )
        )
