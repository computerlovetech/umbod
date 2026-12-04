import pytest

from tests.support.access_logging import MemoryAccessLogSink
from umbod.core.access_logging import AccessLogObserver, AccessLogTransformation, AccessMethod, AccessObservation


@pytest.mark.parametrize("method", [AccessMethod.GET, AccessMethod.OTHER])
def test_transformation_emits_only_the_safe_access_record(
    access_records: MemoryAccessLogSink, method: AccessMethod,
) -> None:
    observer: AccessLogObserver = AccessLogTransformation(access_records)

    observer.observe(AccessObservation(
        method=method, route_template="/files/{file_id}", status_code=201,
        elapsed_ns=18_250_000, request_body_size=24, client_disconnect_observed=False,
    ))

    (record,) = access_records.records
    assert record.model_dump(mode="json") == {
        "method": method.value,
        "route_template": "/files/{file_id}",
        "status_code": 201,
        "duration_ms": 18.25,
        "request_body_size": 24,
        "client_disconnect_observed": False,
    }
