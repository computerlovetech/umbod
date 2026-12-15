import os

import pytest


@pytest.fixture(scope="module")
def reuse_admin_routes() -> bool:
    return os.environ.get("UMBOD_TEST_DISABLE_ROUTE_REUSE") != "1"
