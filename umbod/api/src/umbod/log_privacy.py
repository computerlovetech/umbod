from __future__ import annotations

import logging
import re

_OMITTED = "Log message omitted"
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
    "opentelemetry",
    "requests",
    "urllib3",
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
    if any(record.name == name or record.name.startswith(f"{name}.") for name in _RESTRICTED_LOGGERS):
        return _OMITTED
    return None


def is_credential_key(key: str) -> bool:
    return _CREDENTIAL_KEY.fullmatch(key) is not None


def safe_log_text(value: str) -> str:
    if _SENSITIVE_TEXT.search(value):
        return "[sensitive data omitted]"
    return value
