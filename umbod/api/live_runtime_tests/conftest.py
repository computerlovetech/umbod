import os

import pytest

from live_runtime_tests.support.endpoints import RuntimeEndpoints


RUNTIME_STAGES = {
    "live_development": "Development identity",
    "live_unmapped_identity": "Signed identity before group mappings are seeded",
    "live_signed_identity": "Signed identity with group mappings and direct tool exposure",
    "live_deferred": "Signed identity with deferred tool exposure",
    "live_codemode": "Signed identity with codemode tool exposure",
}


def pytest_configure(config: pytest.Config) -> None:
    for marker, description in RUNTIME_STAGES.items():
        config.addinivalue_line("markers", f"{marker}: {description}")


def pytest_itemcollected(item: pytest.Item) -> None:
    if not any(mark.name in RUNTIME_STAGES for mark in item.iter_markers()):
        raise pytest.UsageError(f"{item.nodeid} needs a live runtime stage marker")


@pytest.fixture(scope="session")
def otlp_bearer_token() -> str:
    return os.environ["UMBOD_TEST_OTLP_BEARER_TOKEN"]


@pytest.fixture(scope="session")
def runtime_endpoints() -> RuntimeEndpoints:
    return RuntimeEndpoints(
        api_base_url=os.environ.get("UMBOD_TEST_API_BASE_URL", "http://localhost:18010"),
        otlp_base_url=os.environ.get("UMBOD_TEST_OTLP_BASE_URL", "http://localhost:14318"),
        mcp_url=os.environ.get("UMBOD_TEST_MCP_URL", "http://localhost:8011/mcp"),
        admin_mcp_url=os.environ.get(
            "UMBOD_TEST_ADMIN_MCP_URL", "http://localhost:8013/mcp",
        ),
        bearer_token=os.environ.get(
            "UMBOD_TEST_BEARER_TOKEN",
            "eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0.eyJzdWIiOiJsb2NhbC10ZXN0LXVzZXIiLCJlbWFpbCI6InRlc3QtdXNlckBleGFtcGxlLmNvbSIsIm5hbWUiOiJMb2NhbCBUZXN0IFVzZXIiLCJncm91cHMiOlsidGVzdCJdfQ.",
        ),
    )
