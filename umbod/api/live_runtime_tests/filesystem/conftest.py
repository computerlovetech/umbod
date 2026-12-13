import os

import pytest

from live_runtime_tests.support.filesystem.homes import home_runtime as home_runtime
from live_runtime_tests.support.filesystem.uploads import native_upload_runtime as native_upload_runtime
from umbod.config import defaults


@pytest.fixture
def filesystem_preview_max_bytes() -> int:
    return int(os.environ.get("UMBOD_TEST_FILESYSTEM_PREVIEW_MAX_BYTES", str(defaults.FILESYSTEM_PREVIEW_MAX_BYTES)))
