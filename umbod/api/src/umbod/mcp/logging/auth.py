import logging
from collections.abc import Mapping

from umbod.log_adapters import UnrecognizedLog
from umbod.logging import LogSeverity, StructuredLogRecord


class _AuthMessages:
    def __init__(self, messages: Mapping[str, tuple[str, str]]) -> None:
        self._messages = messages

    def __call__(self, record: logging.LogRecord) -> StructuredLogRecord | UnrecognizedLog:
        if type(record.msg) is not str or record.msg not in self._messages:
            return UnrecognizedLog.OMIT
        event, body = self._messages[record.msg]
        severity = LogSeverity(record.levelno)
        if severity is LogSeverity.INFO and event in {"oauth.token.rotated", "oauth.client_metadata.validated"}:
            severity = LogSeverity.DEBUG
        return StructuredLogRecord(body, severity, event, {})


adapt_oauth_proxy_log = _AuthMessages({
    "Authorization code not found in client codes: %s": ("oauth.code.not_found", "OAuth authorization code not found"),
    "Authorization code not found: %s": ("oauth.code.not_found", "OAuth authorization code not found"),
    "Authorization code expired: %s": ("oauth.code.expired", "OAuth authorization code expired"),
    "Authorization code client ID mismatch: %s vs %s": ("oauth.code.client_mismatch", "OAuth authorization code client mismatch"),
    "Resource mismatch: client requested %s but server is %s": ("oauth.resource.mismatch", "OAuth resource mismatch"),
    "Refresh token not found for client=%s (token_hash=%s); it was already rotated, expired, or revoked. "
    "Rejecting with invalid_grant, which forces the client to re-authenticate.": (
        "oauth.refresh_token.not_found", "OAuth refresh token not found",
    ),
    "Rotated refresh token reused for client=%s (token_hash=%s); ended its grant": (
        "oauth.refresh_token.reused", "OAuth refresh token reused; grant ended",
    ),
    "Refresh token client_id mismatch: expected %s, got %s": (
        "oauth.refresh_token.client_mismatch", "OAuth refresh token client mismatch",
    ),
    "JTI mapping not found for refresh token: %s": ("oauth.refresh_token.mapping_missing", "OAuth refresh token mapping not found"),
    "Upstream token set not found: %s": ("oauth.token.upstream_missing", "OAuth upstream token set not found"),
    "No upstream refresh token available": ("oauth.refresh_token.unavailable", "OAuth upstream refresh token unavailable"),
    "Upstream OAuth token refresh failed: %s": ("oauth.token.refresh_failed", "OAuth upstream token refresh failed"),
    "Issued new FastMCP tokens (rotated refresh) for client=%s (access_jti=%s, refresh_jti=%s)": (
        "oauth.token.rotated", "OAuth tokens rotated",
    ),
    "JTI mapping not found (token may have expired): jti=%s...": ("oauth.token.mapping_missing", "OAuth token mapping not found"),
    "Failed to revoke token with upstream server: %s": ("oauth.token.revocation_failed", "OAuth upstream token revocation failed"),
    "No JTI mapping found for refresh token": ("oauth.revocation.mapping_missing", "OAuth revocation mapping not found"),
    "No upstream refresh token found": ("oauth.revocation.token_missing", "OAuth revocation token not found"),
    "IdP callback missing code or transaction ID": ("oauth.callback.incomplete", "OAuth callback missing code or transaction ID"),
    "IdP callback error: %s - %s": ("oauth.callback.provider_error", "OAuth callback returned an identity provider error"),
    "IdP callback with invalid transaction ID: %s": ("oauth.callback.invalid_transaction", "OAuth callback transaction invalid or expired"),
    "Transaction %s missing consent_token": ("oauth.callback.consent_missing", "OAuth callback missing consent token"),
    "IdP token exchange failed: %s": ("oauth.token.exchange_failed", "OAuth identity provider token exchange failed"),
    "Error in IdP callback handler: %s": ("oauth.callback.failed", "OAuth callback handler failed"),
    "Blocked IdP callback error redirect to disallowed URI for transaction %s": (
        "oauth.callback.error_redirect_blocked", "OAuth callback error redirect blocked",
    ),
    "Blocked IdP callback redirect to disallowed URI for transaction %s": (
        "oauth.callback.redirect_blocked", "OAuth callback redirect blocked",
    ),
    "Consent binding cookie missing or invalid for transaction %s (possible confused deputy attack)": (
        "oauth.consent.binding_invalid", "OAuth consent binding missing or invalid",
    ),
    "Failed to cull expired OAuth proxy state: %s": ("oauth.state.cleanup_failed", "OAuth state cleanup failed"),
    "Using non-secure cookies for development; deploy with HTTPS for production.": (
        "oauth.cookies.insecure", "OAuth cookies configured without secure transport",
    ),
    "allowed_client_redirect_uris is empty list; no redirect URIs will be accepted. This will block all OAuth clients.": (
        "oauth.redirects.disabled", "OAuth redirect policy blocks all clients",
    ),
    "Authorization consent screen disabled - only use for local development or testing. "
    "In production, this screen protects against confused deputy attacks.": (
        "oauth.consent.disabled", "OAuth authorization consent disabled",
    ),
    "jwt_signing_key is less than 12 characters; it is recommended to use a longer string for the key derivation.": (
        "oauth.signing_key.short", "OAuth signing key is too short",
    ),
})

adapt_jwt_log = _AuthMessages({
    "Bearer token rejected for client %s: token expired": ("oauth.bearer_token.expired", "OAuth access token expired"),
    "Bearer token rejected for client %s: token not yet valid (nbf)": (
        "oauth.bearer_token.not_yet_valid", "OAuth access token not yet valid",
    ),
    "Bearer token rejected for client %s: issuer mismatch (got %r, expected %r)": (
        "oauth.bearer_token.issuer_mismatch", "OAuth access token issuer mismatch",
    ),
    "Bearer token rejected for client %s: audience mismatch (got %r, expected %r)": (
        "oauth.bearer_token.audience_mismatch", "OAuth access token audience mismatch",
    ),
    "Bearer token rejected for client %s: missing required scopes (has %s, requires %s)": (
        "oauth.bearer_token.insufficient_scope", "OAuth access token missing required scopes",
    ),
})

adapt_client_metadata_log = _AuthMessages({
    "CIMD document fetched and validated: %s (client_name=%s)": (
        "oauth.client_metadata.validated", "OAuth client metadata validated",
    ),
    "CIMD fetch failed for %s: %s": ("oauth.client_metadata.fetch_failed", "OAuth client metadata fetch failed"),
    "JTI cache at max capacity (%d), possible attack": ("oauth.replay_cache.full", "OAuth replay cache full"),
    "No matching kid in JWKS, using single available key": ("oauth.jwks.key_fallback", "OAuth verification key fallback"),
})


def adapt_auth_middleware_log(record: logging.LogRecord) -> StructuredLogRecord | UnrecognizedLog:
    if type(record.msg) is not str or record.msg != "Auth error returned: %s (status=%d)":
        return UnrecognizedLog.OMIT
    if not isinstance(record.args, tuple) or len(record.args) != 2:
        return UnrecognizedLog.OMIT
    status = record.args[1]
    if type(status) is not int or not 400 <= status <= 599:
        return UnrecognizedLog.OMIT
    return StructuredLogRecord(
        "OAuth error response", LogSeverity(record.levelno), "oauth.response.error", {"http.response.status_code": status},
    )
