import os

import pytest

from live_runtime_tests.support.filesystem.homes import home_runtime as home_runtime
from live_runtime_tests.support.filesystem.uploads import (
    native_upload_runtime as native_upload_runtime,
    other_upload_api as other_upload_api,
    other_upload_client as other_upload_client,
    other_upload_token as other_upload_token,
    upload_client as upload_client,
    upload_token as upload_token,
)
from umbod.config import defaults


@pytest.fixture
def filesystem_preview_max_bytes() -> int:
    return int(os.environ.get("UMBOD_TEST_FILESYSTEM_PREVIEW_MAX_BYTES", str(defaults.FILESYSTEM_PREVIEW_MAX_BYTES)))
