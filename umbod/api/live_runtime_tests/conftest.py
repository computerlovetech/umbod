import os
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import httpx2
import pytest
from pydantic import SecretStr

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from umbod.core.personal_access_tokens import PersonalAccessTokenMetadata


TOKEN_API_PATH = "/api/me/personal-access-tokens"


RUNTIME_STAGES = {
    "live_development": "Development identity",
    "live_unmapped_identity": "Signed identity before group mappings are seeded",
    "live_signed_identity": "Signed identity with group mappings and direct tool exposure",
    "live_deferred": "Signed identity with deferred tool exposure",
    "live_codemode": "Signed identity with codemode tool exposure",
    "live_installed": "Signed identity across inert connector deployments",
}


def pytest_configure(config: pytest.Config) -> None:
    for marker, description in RUNTIME_STAGES.items():
        config.addinivalue_line("markers", f"{marker}: {description}")


def pytest_itemcollected(item: pytest.Item) -> None:
    if not any(mark.name in RUNTIME_STAGES for mark in item.iter_markers()):
        raise pytest.UsageError(f"{item.nodeid} needs a live runtime stage marker")


@pytest.fixture
def token_has_expiry() -> bool:
    return True


@pytest.fixture
def personal_token(
    runtime_endpoints: RuntimeEndpoints, token_has_expiry: bool,
) -> Iterator[tuple[PersonalAccessTokenMetadata, SecretStr]]:
    headers = {"Authorization": "Bearer " + runtime_endpoints.bearer_token}
    with httpx2.Client(
        base_url=runtime_endpoints.api_base_url,
        headers=headers,
        timeout=30,
    ) as client:
        response = client.post(
            TOKEN_API_PATH,
            json={
                "permissions": {"telemetry": "write"},
                "name": "Codex runtime verification",
                "expires_at": (
                    datetime.now(timezone.utc) + timedelta(hours=1)
                ).isoformat() if token_has_expiry else None,
            },
        )
        assert response.status_code == 201
        assert response.headers["cache-control"] == "no-store"
        data = response.json()
        metadata = PersonalAccessTokenMetadata.model_validate(data["metadata"])
        token = SecretStr(data["token"])
        try:
            assert (data["metadata"]["expires_at"] is not None) == token_has_expiry
            yield metadata, token
        finally:
            revoked = client.delete(TOKEN_API_PATH + "/" + metadata.token_id)
            assert revoked.status_code in (204, 404)


@pytest.fixture
def otlp_bearer_token(personal_token: tuple[PersonalAccessTokenMetadata, SecretStr]) -> str:
    return personal_token[1].get_secret_value()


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
