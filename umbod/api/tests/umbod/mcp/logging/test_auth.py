import json
import logging

import pytest
from fastmcp.server.auth.oauth_proxy.proxy import OAuthProxy
from fastmcp.server.auth.providers.debug import DebugTokenVerifier
from key_value.aio.stores.memory import MemoryStore
from mcp.shared.auth import OAuthClientInformationFull

from umbod.hosting.mcp_logging import configure_mcp_logging
from umbod.logging import configure_server_logging

pytestmark = pytest.mark.usefixtures("isolated_logging")
_PROXY = "fastmcp.server.auth.oauth_proxy.proxy"
_JWT = "fastmcp.server.auth.providers.jwt"
_METADATA = "fastmcp.server.auth.cimd"
_MIDDLEWARE = "fastmcp.server.auth.middleware"


@pytest.mark.parametrize("profile", ["standard", "concise", "raw"])
def test_fastmcp_auth_uses_fixed_diagnostics_without_rendering_arguments(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, profile: str, subtests: pytest.Subtests,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", profile)
    configure_mcp_logging("test", "INFO", configure_server_logging)
    for message, expected in (
        ("Authorization code not found in client codes: %s", "OAuth authorization code not found"),
        ("IdP callback error: %s - %s", "OAuth callback returned an identity provider error"),
        ("IdP token exchange failed: %s", "OAuth identity provider token exchange failed"),
        ("Unexpected FastMCP auth message: %s", "Log message omitted"),
    ):
        with subtests.test(message=message):
            arguments = ("private-credential",) * message.count("%s")
            logging.getLogger(_PROXY).error(message, *arguments)

            output = capsys.readouterr().out
            assert "private-credential" not in output
            payload = json.loads(output)
            assert payload["body"] == expected
            assert payload["severity_text"] == "ERROR"


@pytest.mark.anyio
async def test_fastmcp_missing_refresh_token_reports_reason_without_identifiers(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    proxy = OAuthProxy(
        upstream_authorization_endpoint="https://issuer.test/authorize",
        upstream_token_endpoint="https://issuer.test/token",
        upstream_client_id="umbod",
        token_verifier=DebugTokenVerifier(),
        base_url="https://umbod.test",
        client_storage=MemoryStore(),
        jwt_signing_key="a" * 32,
    )
    client = OAuthClientInformationFull(client_id="private-client")
    configure_mcp_logging("test", "WARNING", configure_server_logging)
    await proxy.load_refresh_token(client, "private-refresh-token")

    output = capsys.readouterr().out
    assert "private" not in output
    payload = json.loads(output)
    assert payload["severity_text"] == "WARNING"
    assert payload["body"] == "OAuth refresh token not found"
    assert payload["attributes"] == {"logger.name": _PROXY, "event.name": "oauth.refresh_token.not_found"}


def test_auth_events_emit_only_fixed_fields(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    configure_mcp_logging("test", "INFO", configure_server_logging)
    for source, message, event in (
        (_PROXY, "Rotated refresh token reused for client=%s (token_hash=%s); ended its grant", "oauth.refresh_token.reused"),
        (_PROXY, "Refresh token client_id mismatch: expected %s, got %s", "oauth.refresh_token.client_mismatch"),
        (_PROXY, "Resource mismatch: client requested %s but server is %s", "oauth.resource.mismatch"),
        (_PROXY, "Failed to revoke token with upstream server: %s", "oauth.token.revocation_failed"),
        (_PROXY, "Consent binding cookie missing or invalid for transaction %s (possible confused deputy attack)",
         "oauth.consent.binding_invalid"),
        (_METADATA, "CIMD fetch failed for %s: %s", "oauth.client_metadata.fetch_failed"),
    ):
        with subtests.test(event=event):
            arguments = ("private-value",) * message.count("%")
            logging.getLogger(source).warning(message, *arguments, extra={"client": "private-client"})

            output = capsys.readouterr().out
            assert "private" not in output
            payload = json.loads(output)
            assert payload["attributes"] == {"logger.name": source, "event.name": event}
            assert payload["severity_text"] == "WARNING"


def test_jwt_rejections_keep_safe_descriptions(
    capsys: pytest.CaptureFixture[str], subtests: pytest.Subtests,
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    for detail, reason, description in (
        ("token expired", "expired", "expired"),
        ("token not yet valid (nbf)", "not_yet_valid", "not yet valid"),
        ("issuer mismatch (got %r, expected %r)", "issuer_mismatch", "issuer mismatch"),
        ("audience mismatch (got %r, expected %r)", "audience_mismatch", "audience mismatch"),
        ("missing required scopes (has %s, requires %s)", "insufficient_scope", "missing required scopes"),
    ):
        with subtests.test(reason=reason):
            message = f"Bearer token rejected for client %s: {detail}"
            logging.getLogger(_JWT).warning(message, *(("private-value",) * message.count("%")))

            output = capsys.readouterr().out
            assert "private" not in output
            payload = json.loads(output)
            assert payload["attributes"]["event.name"] == f"oauth.bearer_token.{reason}"
            assert payload["body"] == f"OAuth access token {description}"


def test_auth_middleware_exports_only_valid_error_status(capsys: pytest.CaptureFixture[str]) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    logger = logging.getLogger(_MIDDLEWARE)
    for status in (401, 200, 999, 401.5):
        logger.info("Auth error returned: %s (status=%d)", "private-error", status)

    output = capsys.readouterr().out
    assert "private" not in output
    valid, *invalid = [json.loads(line) for line in output.splitlines()]
    assert valid["attributes"] == {
        "logger.name": _MIDDLEWARE, "event.name": "oauth.response.error", "http.response.status_code": 401,
    }
    assert [entry["body"] for entry in invalid] == ["Log message omitted"] * 3


@pytest.mark.parametrize(("source", "message", "event"), [
    (_METADATA, "CIMD document fetched and validated: %s (client_name=%s)", "oauth.client_metadata.validated"),
    (_PROXY, "Issued new FastMCP tokens (rotated refresh) for client=%s (access_jti=%s, refresh_jti=%s)",
     "oauth.token.rotated"),
])
def test_routine_auth_success_is_debug_only(
    capsys: pytest.CaptureFixture[str], source: str, message: str, event: str,
) -> None:
    logger = logging.getLogger(source)
    arguments = ("private-value",) * message.count("%s")
    configure_mcp_logging("test", "INFO", configure_server_logging)
    logger.info(message, *arguments)
    assert not capsys.readouterr().out

    configure_mcp_logging("test", "DEBUG", configure_server_logging)
    logger.info(message, *arguments)
    output = capsys.readouterr().out
    assert "private" not in output
    payload = json.loads(output)
    assert payload["severity_text"] == "DEBUG"
    assert payload["attributes"]["event.name"] == event
