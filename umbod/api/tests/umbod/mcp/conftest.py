import os

import pytest

from tests.support.fastmcp_applications import CheckedToolSchemas


@pytest.fixture(scope="session")
def reuse_tool_schemas() -> bool:
    return os.environ.get("UMBOD_TEST_DISABLE_SCHEMA_REUSE") != "1"


@pytest.fixture(scope="module")
def tool_schemas(reuse_tool_schemas: bool) -> CheckedToolSchemas:
    return CheckedToolSchemas(reuse=reuse_tool_schemas)
