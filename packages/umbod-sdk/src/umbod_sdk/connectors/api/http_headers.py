import re

from umbod_sdk.connectors.declaration import is_http_target_id

MAX_HEADERS = 16
_RESPONSE_NAMES = frozenset({"link", "retry-after", "etag", "location", "x-total-count"})
_RESPONSE_VALUE = re.compile(r"[ -~]{0,4096}")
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


def validate_response_headers(names: tuple[str, ...]) -> None:
    if type(names) is not tuple or len(names) > MAX_HEADERS:
        raise ValueError("Expected at most 16 response headers")
    seen: set[str] = set()
    for name in names:
        if type(name) is not str or not name.isascii() or name.lower() not in _RESPONSE_NAMES:
            raise ValueError("Unsupported HTTP response header")
        if name.lower() in seen:
            raise ValueError("Duplicate HTTP response header")
        seen.add(name.lower())


def project_response_headers(
    names: tuple[str, ...], headers: tuple[tuple[str, str], ...]
) -> dict[str, str]:
    validate_response_headers(names)
    selected = {name.lower(): name for name in names}
    result: dict[str, str] = {}
    for name, value in headers:
        if type(name) is not str:
            raise ValueError("Invalid HTTP response header name")
        if not name.isascii() or name.lower() not in selected:
            continue
        declared = selected[name.lower()]
        if declared in result or type(value) is not str or not _RESPONSE_VALUE.fullmatch(value):
            raise ValueError("Invalid HTTP response header")
        result[declared] = value
    return result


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
