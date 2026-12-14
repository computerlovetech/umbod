import re

from umbod_sdk.connectors.declaration import is_http_target_id

MAX_HEADERS = 16
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}")
_VALUE = re.compile(r"[!-~](?:[ -~]{0,510}[!-~])?")
_RESERVED = frozenset({
    "accept-encoding", "authorization", "connection", "cookie", "cookie2", "expect", "forwarded",
    "host", "keep-alive", "max-forwards", "origin", "range", "referer", "set-cookie", "te", "trailer",
    "transfer-encoding", "upgrade", "via", "x-forwarded", "x-host", "x-http-method", "x-http-method-override",
    "x-method-override", "x-original-url", "x-real-ip", "x-rewrite-url",
})
_RESERVED_PREFIXES = ("content-", "proxy-", "sec-", "x-forwarded-", "x-original-", "x-rewrite-")
_CREDENTIAL = re.compile(r"auth|token|secret|password|credential|api-?key|(?:^|-)key(?:-|$)|signature", re.IGNORECASE)


def validate_token_slot(value: str) -> None:
    if not is_http_target_id(value):
        raise ValueError("HTTP token slot must match [a-z][a-z0-9_]{0,63}")


def validate_token_header_name(name: object) -> None:
    if type(name) is not str or not _NAME.fullmatch(name):
        raise ValueError("Invalid HTTP header name")
    if name.lower() in _RESERVED or name.lower().startswith(_RESERVED_PREFIXES):
        raise ValueError("Reserved HTTP header name")


def validate_header_name(name: object) -> None:
    validate_token_header_name(name)
    if isinstance(name, str) and name.lower() != "idempotency-key" and _CREDENTIAL.search(name):
        raise ValueError("Credential headers require an administrator token mapping")


def validate_header_value(value: object) -> None:
    if type(value) is not str or not _VALUE.fullmatch(value):
        raise ValueError("Expected 1 to 512 printable ASCII characters without surrounding whitespace")
