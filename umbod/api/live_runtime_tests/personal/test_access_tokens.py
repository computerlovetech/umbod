import os
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from umbod.core.personal_access_tokens import PersonalAccessTokenMetadata
from umbod.core.personal_access_tokens.access import (
    TELEMETRY_INGEST_SCOPE,
    TELEMETRY_TOKEN_AUDIENCE,
)

TOKEN_API_PATH = "/api/me/personal-access-tokens"


@pytest.mark.live_development
@pytest.mark.live_signed_identity
def test_running_setup_advertises_configured_collector_not_forwarded_origin(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    bearer = os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN", runtime_endpoints.bearer_token)
    with httpx.Client(timeout=30) as client:
        response = client.get(
            runtime_endpoints.api_base_url + "/api/me/telemetry/setup",
            headers={
                "Authorization": "Bearer " + bearer,
                "Forwarded": "proto=https;host=forged.runtime.invalid",
                "X-Forwarded-Host": "forged.runtime.invalid",
                "X-Forwarded-Proto": "https",
            },
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "status": "available",
            "logs_endpoint": "https://collector.runtime.invalid/otlp/v1/logs",
        }
        if "UMBOD_TEST_MEMBER_BEARER_TOKEN" in os.environ:
            denied = client.get(runtime_endpoints.api_base_url + "/api/me/telemetry/setup")
            assert denied.status_code == 401
            assert denied.headers["cache-control"] == "no-store"


@pytest.mark.live_development
@pytest.mark.live_signed_identity
@pytest.mark.parametrize("harness", ["codex", "claude-code"])
def test_running_claim_redeems_once_and_authorizes_collector_ingestion(
    runtime_endpoints: RuntimeEndpoints, harness: str,
) -> None:
    bearer = os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN", runtime_endpoints.bearer_token)
    personal_headers = {"Authorization": "Bearer " + bearer}
    with httpx.Client(base_url=runtime_endpoints.api_base_url, timeout=10, trust_env=False) as client:
        prepared = client.post("/api/me/telemetry/install-claims", json={"harness": harness}, headers=personal_headers)
        assert prepared.status_code == 201
        assert prepared.headers["cache-control"] == "no-store"
        claim_headers = {"Authorization": "Bearer " + prepared.json()["code"]}
        exchange = f"/api/install/v1/{harness}/telemetry/redeem"
        redeemed = client.post(exchange, headers=claim_headers)
        assert redeemed.status_code == 200
        token = SecretStr(redeemed.json()["token"])
        token_id = token.get_secret_value().split("_")[3]
        try:
            assert redeemed.headers["cache-control"] == "no-store"
            assert redeemed.json()["logs_endpoint"] == "https://collector.runtime.invalid/otlp/v1/logs"
            assert client.post(exchange, headers=claim_headers).status_code == 401
            logs = client.post(
                runtime_endpoints.otlp_base_url + "/v1/logs", json={},
                headers={"Authorization": "Bearer " + token.get_secret_value()},
            )
            assert logs.status_code == 200
        finally:
            revoked = client.delete(TOKEN_API_PATH + "/" + token_id, headers=personal_headers)
            assert revoked.status_code == 204


@pytest.mark.live_development
@pytest.mark.skipif(
    "UMBOD_TEST_MEMBER_BEARER_TOKEN" in os.environ,
    reason="Requires the local development runtime stage",
)
@pytest.mark.parametrize("signal", ["logs", "metrics", "traces"])
def test_running_local_user_token_revocation_is_immediate(
    runtime_endpoints: RuntimeEndpoints,
    personal_token: tuple[PersonalAccessTokenMetadata, SecretStr],
    signal: str,
) -> None:
    metadata, token = personal_token
    assert metadata.owner.issuer == "urn:umbod:local"
    user_headers = {"Authorization": "Bearer " + runtime_endpoints.bearer_token}
    token_headers = {"Authorization": "Bearer " + token.get_secret_value()}
    with httpx.Client(timeout=30) as client:
        listed = client.get(
            runtime_endpoints.api_base_url + TOKEN_API_PATH, headers=user_headers
        )
        assert listed.status_code == 200
        assert any(item["token_id"] == metadata.token_id for item in listed.json())
        assert token.get_secret_value() not in listed.text
        assert "digest" not in listed.text
        endpoint = runtime_endpoints.otlp_base_url + "/v1/" + signal
        assert client.post(endpoint, json={}, headers=token_headers).status_code == 200
        revoked = client.delete(
            runtime_endpoints.api_base_url + TOKEN_API_PATH + "/" + metadata.token_id,
            headers=user_headers,
        )
        assert revoked.status_code == 204
        listed = client.get(
            runtime_endpoints.api_base_url + TOKEN_API_PATH, headers=user_headers
        )
        assert listed.status_code == 200
        assert all(item["token_id"] != metadata.token_id for item in listed.json())
        repeated = client.delete(
            runtime_endpoints.api_base_url + TOKEN_API_PATH + "/" + metadata.token_id,
            headers=user_headers,
        )
        assert repeated.status_code == 404
        assert client.post(endpoint, json={}, headers=token_headers).status_code == 401

verified_user_stage = pytest.mark.skipif(
    "UMBOD_TEST_MEMBER_BEARER_TOKEN" not in os.environ,
    reason="Requires the verified-user runtime stage",
)


@pytest.fixture
def token_has_expiry() -> bool:
    return True


@pytest.fixture
def personal_token(
    runtime_endpoints: RuntimeEndpoints, token_has_expiry: bool,
) -> Iterator[tuple[PersonalAccessTokenMetadata, SecretStr]]:
    headers = {"Authorization": "Bearer " + runtime_endpoints.bearer_token}
    with httpx.Client(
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


@pytest.mark.live_signed_identity
@verified_user_stage
def test_running_personal_token_allows_only_telemetry_ingestion(
    runtime_endpoints: RuntimeEndpoints,
    personal_token: tuple[PersonalAccessTokenMetadata, SecretStr],
) -> None:
    metadata, token = personal_token
    assert metadata.audience == TELEMETRY_TOKEN_AUDIENCE
    assert metadata.scopes == (TELEMETRY_INGEST_SCOPE,)
    headers = {"Authorization": "Bearer " + token.get_secret_value()}
    with httpx.Client(headers=headers, timeout=30) as client:
        for signal in ("logs", "metrics", "traces"):
            collected = client.post(
                runtime_endpoints.otlp_base_url + "/v1/" + signal, json={}
            )
            assert collected.status_code == 200, f"OTLP {signal} ingestion failed"
        for path in (
            "/api/me/profile",
            TOKEN_API_PATH,
            "/api/admin/overview",
        ):
            denied = client.get(runtime_endpoints.api_base_url + path)
            assert denied.status_code == 401
        analytics = client.post(
            runtime_endpoints.api_base_url + "/api/admin/telemetry/log-counts",
            json={},
        )
        assert analytics.status_code == 401
        mcp = client.post(
            runtime_endpoints.mcp_url,
            headers={"Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert mcp.status_code == 401


@pytest.mark.live_signed_identity
@verified_user_stage
def test_running_personal_log_counts_exclude_foreign_and_shared_exports(
    runtime_endpoints: RuntimeEndpoints,
    personal_token: tuple[PersonalAccessTokenMetadata, SecretStr],
    otlp_bearer_token: str,
) -> None:
    _, token = personal_token
    source = f"personal-log-counts-{uuid4().hex}"
    payload = {"resourceLogs": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": source}}]},
        "scopeLogs": [{"logRecords": [{"eventName": "personal.analytics.runtime"}]}],
    }]}
    query = {
        "time_range": {"start": "2020-01-01T00:00:00Z", "end": "2100-01-01T00:00:00Z"},
        "filters": [{"dimension": "source", "values": [source]}],
        "group_by": [],
        "bucketing": {"kind": "none"},
        "pagination": {"limit": 10, "offset": 0},
    }
    with httpx.Client(timeout=30) as client:
        for credential in (token.get_secret_value(), otlp_bearer_token):
            exported = client.post(
                runtime_endpoints.otlp_base_url + "/v1/logs",
                json=payload,
                headers={"Authorization": "Bearer " + credential},
            )
            assert exported.status_code == 200
        for credential, expected_count in (
            (runtime_endpoints.bearer_token, 1),
            (os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"], 0),
        ):
            counted = client.post(
                runtime_endpoints.api_base_url + "/api/me/telemetry/log-counts",
                json=query,
                headers={"Authorization": "Bearer " + credential},
            )
            assert counted.status_code == 200
            assert counted.json() == {
                "has_more": False,
                "rows": [{"groups": [], "count": expected_count, "bucket": {"kind": "none"}}],
            }


@pytest.mark.live_signed_identity
@verified_user_stage
def test_running_activity_reports_include_only_owned_exports(
    runtime_endpoints: RuntimeEndpoints,
    personal_token: tuple[PersonalAccessTokenMetadata, SecretStr],
    otlp_bearer_token: str,
) -> None:
    _, token = personal_token
    session_id = f"activity-{uuid4().hex}"
    tool = f"read-{uuid4().hex}"
    payload = {"resourceLogs": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "codex"}}]},
        "scopeLogs": [{"logRecords": [{
            "eventName": "codex.tool_result",
            "attributes": [
                {"key": "session.id", "value": {"stringValue": session_id}},
                {"key": "tool.name", "value": {"stringValue": tool}},
                {"key": "success", "value": {"boolValue": True}},
            ],
        }]}],
    }]}
    activity_url = runtime_endpoints.api_base_url + "/api/me/activity"
    owner_headers = {"Authorization": "Bearer " + runtime_endpoints.bearer_token}
    foreign_headers = {"Authorization": "Bearer " + os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"]}
    with httpx.Client(timeout=30) as client:
        for credential in (token.get_secret_value(), otlp_bearer_token):
            exported = client.post(
                runtime_endpoints.otlp_base_url + "/v1/logs", json=payload,
                headers={"Authorization": "Bearer " + credential},
            )
            assert exported.status_code == 200
        now = datetime.now(timezone.utc)
        selection = {
            "from": (now - timedelta(days=1)).isoformat(), "to": (now + timedelta(days=1)).isoformat(),
            "operation": "execute_tool", "tool": tool,
        }
        summary = client.get(activity_url + "/summary", params=selection, headers=owner_headers)
        assert summary.status_code == 200
        assert summary.json()["totals"]["tool_executions"] == 1
        operations = client.get(activity_url + "/operations", params=selection, headers=owner_headers)
        assert operations.status_code == 200
        assert session_id not in operations.text
        operation, = operations.json()["items"]
        assert operation["tool"] == tool
        operation_url = activity_url + "/operations/" + operation["id"]
        detail = client.get(operation_url, headers=owner_headers)
        assert detail.status_code == 200
        assert detail.json()["operation"] == operation
        assert session_id not in detail.text
        foreign_summary = client.get(activity_url + "/summary", params=selection, headers=foreign_headers)
        assert foreign_summary.status_code == 200
        assert foreign_summary.json()["totals"]["tool_executions"] == 0
        foreign_operations = client.get(activity_url + "/operations", params=selection, headers=foreign_headers)
        assert foreign_operations.status_code == 200
        assert foreign_operations.json()["items"] == []
        assert client.get(operation_url, headers=foreign_headers).status_code == 404


@pytest.mark.live_signed_identity
@verified_user_stage
@pytest.mark.parametrize("token_has_expiry", [True, False], ids=["finite", "never"])
def test_running_owner_revocation_is_visible_to_collector_across_api_processes(
    runtime_endpoints: RuntimeEndpoints,
    personal_token: tuple[PersonalAccessTokenMetadata, SecretStr],
) -> None:
    metadata, token = personal_token
    user_headers = {"Authorization": "Bearer " + runtime_endpoints.bearer_token}
    token_headers = {"Authorization": "Bearer " + token.get_secret_value()}
    with httpx.Client(timeout=30) as client:
        listed = client.get(
            runtime_endpoints.api_base_url + TOKEN_API_PATH,
            headers=user_headers,
        )
        assert listed.status_code == 200
        assert metadata.model_dump(mode="json") in listed.json()
        assert token.get_secret_value() not in listed.text
        assert "digest" not in listed.text
        foreign_headers = {
            "Authorization": "Bearer " + os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"],
        }
        foreign = client.delete(
            runtime_endpoints.api_base_url + TOKEN_API_PATH + "/" + metadata.token_id,
            headers=foreign_headers,
        )
        assert foreign.status_code == 404
        collected = client.post(
            runtime_endpoints.otlp_base_url + "/v1/logs",
            json={},
            headers=token_headers,
        )
        assert collected.status_code == 200
        revoked = client.delete(
            os.environ["UMBOD_TEST_API_B_BASE_URL"]
            + TOKEN_API_PATH
            + "/"
            + metadata.token_id,
            headers=user_headers,
        )
        assert revoked.status_code == 204
        listed = client.get(
            runtime_endpoints.api_base_url + TOKEN_API_PATH, headers=user_headers
        )
        assert listed.status_code == 200
        assert all(item["token_id"] != metadata.token_id for item in listed.json())
        repeated = client.delete(
            runtime_endpoints.api_base_url + TOKEN_API_PATH + "/" + metadata.token_id,
            headers=user_headers,
        )
        assert repeated.status_code == 404
        rejected = client.post(
            runtime_endpoints.otlp_base_url + "/v1/logs",
            json={},
            headers=token_headers,
        )
        assert rejected.status_code == 401
