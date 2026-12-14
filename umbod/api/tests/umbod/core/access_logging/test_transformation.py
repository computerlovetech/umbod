import pytest

from tests.support.access_logging import MemoryAccessLogSink
from umbod.core.access_logging import AccessLogObserver, AccessLogTransformation, AccessMethod, AccessObservation
from umbod.core.access_logging.models import TracedAccessCorrelation


@pytest.mark.parametrize("method", [AccessMethod.GET, AccessMethod.OTHER])
def test_transformation_emits_only_the_safe_access_record(
    access_records: MemoryAccessLogSink, method: AccessMethod,
) -> None:
    observer: AccessLogObserver = AccessLogTransformation(access_records)

    observer.observe(AccessObservation(
        correlation=TracedAccessCorrelation(request_id="a" * 32, trace_id="b" * 32, span_id="c" * 16),
        method=method, route_template="/files/{file_id}", status_code=201,
        elapsed_ns=18_250_000, request_body_size=24, client_disconnect_observed=False,
    ))

    (record,) = access_records.records
    assert record.model_dump(mode="json") == {
        "correlation": {"request_id": "a" * 32, "trace_id": "b" * 32, "span_id": "c" * 16},
        "method": method.value,
        "route_template": "/files/{file_id}",
        "status_code": 201,
        "duration_ms": 18.25,
        "request_body_size": 24,
        "client_disconnect_observed": False,
    }
