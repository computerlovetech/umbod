import json
import os
from pathlib import Path

import pytest

from tests.support.fastmcp_applications import CheckedToolSchemas


@pytest.fixture
def mcp_connector_deployment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    availability_path = tmp_path / "connectors.json"
    availability_path.write_text(
        json.dumps({"connectors": [{"id": "slack"}, {"id": "test"}]}), encoding="utf-8"
    )
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))


@pytest.fixture(scope="module")
def reuse_tool_schemas() -> bool:
    return os.environ.get("UMBOD_TEST_DISABLE_SCHEMA_REUSE") != "1"


@pytest.fixture(scope="module")
def tool_schemas(reuse_tool_schemas: bool) -> CheckedToolSchemas:
    return CheckedToolSchemas(reuse=reuse_tool_schemas)
