from __future__ import annotations

import logging
import re
from collections.abc import Mapping

_OMITTED = "Log message omitted"
_OAUTH_PROXY = "fastmcp.server.auth.oauth_proxy.proxy"
_PROXY_MESSAGES: Mapping[str, str] = {
    "Authorization code not found in client codes: %s": "OAuth authorization code not found",
    "Authorization code not found: %s": "OAuth authorization code not found",
    "Authorization code expired: %s": "OAuth authorization code expired",
    "Authorization code client ID mismatch: %s vs %s": "OAuth authorization code client mismatch",
    "JTI mapping not found for refresh token: %s": "OAuth refresh token mapping not found",
    "Upstream token set not found: %s": "OAuth upstream token set not found",
    "No upstream refresh token available": "OAuth upstream refresh token unavailable",
    "Upstream OAuth token refresh failed: %s": "OAuth upstream token refresh failed",
    "IdP callback missing code or transaction ID": "OAuth callback missing code or transaction ID",
    "IdP callback error: %s - %s": "OAuth callback returned an identity provider error",
    "IdP callback with invalid transaction ID: %s": "OAuth callback transaction invalid or expired",
    "Transaction %s missing consent_token": "OAuth callback missing consent token",
    "IdP token exchange failed: %s": "OAuth identity provider token exchange failed",
    "Error in IdP callback handler: %s": "OAuth callback handler failed",
}
_RESTRICTED_LOGGERS = (
    "fastmcp.server.auth",
    "fastmcp.client.auth",
    "fastmcp.client.from_server",
    "fastmcp.client.logging",
    "fastmcp.client.oauth_callback",
    "mcp.server.auth",
    "mcp.client.auth",
    "mcp.client.streamable_http",
    "mcp.server.streamable_http",
    "mcp.server.streamable_http_manager",
    "authlib",
    "aiobotocore",
    "boto3",
    "botocore",
    "httpcore",
    "httpcore2",
    "httpx",
    "httpx2",
    "uvicorn.access",
)
_CREDENTIAL_FIELD = (
    r"(?:authorization|proxy[_.-]?authorization|(?:set[_.-]?)?cookie|(?:access|refresh|id|session|bearer|consent)"
    r"[_.-]?token|token|(?:auth(?:orization)?[_.-]?)?code|code[_.-]?verifier|client[_.-]?secret|"
    r"(?:x[_.-]?)?api[_.-]?key|password|passwd|private[_.-]?key|credentials?|oauth[_.-]?state|"
    r"(?:aws[_.-]?)?(?:secret[_.-]?access[_.-]?key|access[_.-]?key[_.-]?id|session[_.-]?token)|"
    r"x[_.-](?:umbod[_.-]upload[_.-]token|auth[_.-]request[_.-]id[_.-]token|forwarded[_.-]access[_.-]token)|"
    r"(?:mcp[_.-])?session[_.-]?id)"
)
_CREDENTIAL_KEY = re.compile(rf"(?:[^.]+\.)*{_CREDENTIAL_FIELD}", re.IGNORECASE)
_SENSITIVE_TEXT = re.compile(
    rf"(?i)(?<![\w-]){_CREDENTIAL_FIELD}[\"']?\s*[:=]"
    r"|\b(?:bearer|basic)\s+[A-Za-z0-9._~+/-]+=*"
    r"|\bumbod_(?:pat|agent)_v1_[A-Za-z0-9_-]+"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    r"|[?&]state="
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|://[^\s/]*@"
    r"|\bhttps?://[^\s\"'<>]*[?#]"
)


def protected_log_body(record: logging.LogRecord) -> str | None:
    if record.name == _OAUTH_PROXY and type(record.msg) is str:
        return _PROXY_MESSAGES.get(record.msg, _OMITTED)
    if any(record.name == name or record.name.startswith(f"{name}.") for name in _RESTRICTED_LOGGERS):
        return _OMITTED
    return None


def is_credential_key(key: str) -> bool:
    return _CREDENTIAL_KEY.fullmatch(key) is not None


def safe_log_text(value: str) -> str:
    if _SENSITIVE_TEXT.search(value):
        return "[sensitive data omitted]"
    return value
