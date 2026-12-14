import logging

from umbod.log_adapters import StructuredLogAdapter, UnrecognizedLog
from umbod.logging import LogSeverity, StructuredAttributeValue, StructuredLogRecord

_REQUEST_TEMPLATE = 'HTTP Request: %s %s "%s %d %s"'
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "DELETE", "CONNECT", "OPTIONS", "TRACE", "PATCH"})
_VERSIONS = {"HTTP/1.0": "1.0", "HTTP/1.1": "1.1", "HTTP/2": "2", "HTTP/3": "3"}


def _response_severity(status: int) -> LogSeverity:
    if status == 429 or status >= 500:
        return LogSeverity.WARNING
    if status >= 400:
        return LogSeverity.INFO
    return LogSeverity.DEBUG


def create_http_log_adapters() -> dict[str, StructuredLogAdapter]:
    return {"httpx": _adapt_httpx_log, "httpx2": _adapt_httpx_log}


def _adapt_httpx_log(record: logging.LogRecord) -> StructuredLogRecord | UnrecognizedLog:
    if record.levelno != logging.INFO or type(record.msg) is not str or record.msg != _REQUEST_TEMPLATE:
        return UnrecognizedLog.OMIT
    if not isinstance(record.args, tuple) or len(record.args) != 5:
        return UnrecognizedLog.OMIT
    method, _, version, status, _ = record.args
    if type(status) is not int or not 100 <= status <= 599:
        return UnrecognizedLog.OMIT
    attributes: dict[str, StructuredAttributeValue] = {
        "http.request.method": method if type(method) is str and method in _METHODS else "_OTHER",
        "http.response.status_code": status,
    }
    if type(version) is str and version in _VERSIONS:
        attributes["network.protocol.version"] = _VERSIONS[version]
    return StructuredLogRecord("Outbound HTTP response", _response_severity(status), "http.client.response", attributes)
