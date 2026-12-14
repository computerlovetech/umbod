import io
import json
import logging
from types import ModuleType

import httpx
import httpx2
import pytest

from umbod.hosting.http_logging import configure_http_log_adapters
from umbod.hosting.mcp_logging import configure_mcp_logging
from umbod.logging import configure_local_server_logging, configure_server_logging

pytestmark = pytest.mark.usefixtures("isolated_logging")
_TEMPLATE = 'HTTP Request: %s %s "%s %d %s"'


def _configure(level: str) -> None:
    configure_server_logging("test", level, adapters=configure_http_log_adapters(level))


@pytest.mark.anyio
@pytest.mark.parametrize("native", [httpx, httpx2])
@pytest.mark.parametrize("profile", ["standard", "concise", "raw"])
async def test_http_client_emits_only_approved_response_fields(
    native: ModuleType, profile: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def respond(request: httpx.Request | httpx2.Request) -> httpx.Response | httpx2.Response:
        return native.Response(
            429, extensions={"http_version": b"HTTP/2", "reason_phrase": b"private-reason"},
            headers={"Set-Cookie": "private-cookie"}, content=b"private-response",
        )

    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", profile)
    _configure("WARNING")
    async with native.AsyncClient(transport=native.MockTransport(respond)) as client:
        await client.post(
            "https://private-host.test/private-path?code=private-code",
            headers={"Authorization": "Bearer private-token"}, content=b"private-request",
        )

    output = capsys.readouterr().out
    assert "private" not in output
    payload = json.loads(output)
    assert payload["body"] == "Outbound HTTP response"
    assert payload["severity_text"] == "WARNING"
    assert payload["attributes"] == {
        "logger.name": native.__name__, "event.name": "http.client.response",
        "http.request.method": "POST", "http.response.status_code": 429, "network.protocol.version": "2",
    }


@pytest.mark.parametrize("source", ["httpx", "httpx2"])
@pytest.mark.parametrize(("level", "expected"), [
    ("DEBUG", [(200, "DEBUG"), (302, "DEBUG"), (404, "INFO"), (429, "WARNING"), (503, "WARNING")]),
    ("INFO", [(404, "INFO"), (429, "WARNING"), (503, "WARNING")]),
    ("WARNING", [(429, "WARNING"), (503, "WARNING")]),
    ("ERROR", []),
])
def test_local_mcp_filters_on_response_severity(
    source: str, level: str, expected: list[tuple[int, str]], capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", level, configure_local_server_logging)
    logger = logging.getLogger(source)
    for status in (200, 302, 404, 429, 503):
        logger.info(_TEMPLATE, "GET", "private-url", "HTTP/1.1", status, "private-reason")

    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(event["attributes"]["http.response.status_code"], event["severity_text"]) for event in events] == expected


@pytest.mark.parametrize("source", ["httpx", "httpx2"])
def test_promoted_responses_do_not_expose_raw_info_to_existing_handlers(
    source: str, capsys: pytest.CaptureFixture[str],
) -> None:
    other_output = io.StringIO()
    logging.getLogger().setLevel(logging.WARNING)
    logging.getLogger().addHandler(logging.StreamHandler(other_output))
    logger = logging.getLogger(source)
    _configure("WARNING")
    _configure("WARNING")
    for status in (200, 404, 503):
        logger.info(_TEMPLATE, "GET", "https://private.test/?code=private", "HTTP/2", status, "private-reason")

    output = capsys.readouterr().out
    assert "private" not in output
    assert json.loads(output)["attributes"]["http.response.status_code"] == 503
    assert not other_output.getvalue()

    _configure("ERROR")
    assert not logger.isEnabledFor(logging.INFO)
    _configure("INFO")
    logger.info("ordinary message")
    assert "ordinary message" in other_output.getvalue()


def test_warning_promotion_restores_an_existing_logger_threshold() -> None:
    source = logging.getLogger("httpx")
    source.setLevel(logging.ERROR)
    _configure("WARNING")
    _configure("WARNING")
    _configure("INFO")
    assert source.getEffectiveLevel() == logging.ERROR


def test_untrusted_method_and_protocol_are_not_exported(capsys: pytest.CaptureFixture[str]) -> None:
    _configure("INFO")
    logging.getLogger("httpx").info(_TEMPLATE, "PRIVATE", "private-url", "HTTP/private", 400, "private-reason")

    payload = json.loads(capsys.readouterr().out)
    assert payload["attributes"] == {
        "logger.name": "httpx", "event.name": "http.client.response",
        "http.request.method": "_OTHER", "http.response.status_code": 400,
    }


def test_unknown_or_malformed_http_records_remain_private_in_raw(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    _configure("INFO")
    logger = logging.getLogger("httpx2")
    logger.info("Unexpected response: %s", "private-value")
    logger.info(_TEMPLATE, "POST", "private-url", "HTTP/2", 700, "private-reason")
    logger.info(_TEMPLATE, "GET", "private-url", "HTTP/1.1", 401.5, "private-reason")

    output = capsys.readouterr().out
    assert "private" not in output
    assert [json.loads(line)["body"] for line in output.splitlines()] == ["Log message omitted"] * 3
