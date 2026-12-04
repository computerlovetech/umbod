import pytest

from tests.support.access_logging import MemoryAccessLogSink


@pytest.fixture
def access_records() -> MemoryAccessLogSink:
    return MemoryAccessLogSink()
