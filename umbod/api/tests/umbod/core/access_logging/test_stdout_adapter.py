import json

import pytest

from umbod.core.access_logging import AccessLogRecord, AccessMethod
from umbod.core.access_logging.models import TracedAccessCorrelation
from umbod.core.access_logging.adapters.stdout import StdoutAccessLogSink
from umbod.core.access_logging.models import NoRequestBodySize, NoResponseStatus
from umbod.logging import configure_server_logging


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize("profile", ["standard", "concise", "raw"])
def test_disconnect_before_response_preserves_null_status_and_unobserved_size(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, profile: str,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", profile)
    configure_server_logging("test", "INFO")
    record = AccessLogRecord(
        correlation=TracedAccessCorrelation(request_id="a" * 32, trace_id="b" * 32, span_id="c" * 16),
        method=AccessMethod.POST, route_template="/files/{file_id}", status_code=NoResponseStatus.NOT_SENT,
        duration_ms=2.5, request_body_size=NoRequestBodySize.NOT_OBSERVED, client_disconnect_observed=True,
    )

    StdoutAccessLogSink().write(record)

    payload = json.loads(capsys.readouterr().out)
    assert payload["body"] == "HTTP request"
    assert payload["severity_text"] == "INFO"
    assert payload["trace_id"] == "b" * 32
    assert payload["span_id"] == "c" * 16
    assert payload["attributes"] == {
        "request.id": "a" * 32,
        "logger.name": "umbod.http.access",
        "event.name": "umbod.http.access",
        "http.request.method": "POST",
        "http.route": "/files/{file_id}",
        "http.response.status_code": None,
        "http.server.duration_ms": 2.5,
        "http.client.disconnect_observed": True,
    }
