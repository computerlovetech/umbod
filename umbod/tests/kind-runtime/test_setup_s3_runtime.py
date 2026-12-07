import asyncio
import base64
import http.client
import io
import json
from unittest.mock import Mock

import pytest

import setup_s3_runtime


@pytest.mark.parametrize("status", [200, 307, 412])
def test_raw_transfer_preserves_signed_target_and_binary_without_authentication(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: int,
) -> None:
    content = b"\x00\xff\x80\r\n"
    target = "/bucket/object%20name?X-Amz-Signature=private-signature&X-Amz-Credential=private-credential%2Fscope"
    headers = {"Content-Type": "application/octet-stream", "If-None-Match": "*"}
    connection = Mock(spec=["putrequest", "putheader", "endheaders", "getresponse", "close"])
    response = connection.getresponse.return_value
    response.status = status
    response.read.return_value = b"<Error><Code>PreconditionFailed</Code><Message>private-body</Message></Error>" if status == 412 else b""
    response.getheader.side_effect = ['"opaque-etag"', "0"]
    factory = Mock(return_value=connection)
    monkeypatch.setattr(setup_s3_runtime.http.client, "HTTPConnection", factory)
    monkeypatch.setattr(setup_s3_runtime.sys, "stdin", io.StringIO(json.dumps({
        "url": "http://umbod-runtime-s3:5000" + target, "method": "PUT", "headers": headers,
        "content_base64": base64.b64encode(content).decode("ascii"),
    })))
    setup_s3_runtime.transfer()
    factory.assert_called_once_with("umbod-runtime-s3", 5000, timeout=60)
    connection.putrequest.assert_called_once_with("PUT", target, skip_accept_encoding=True, skip_host=False)
    assert connection.putheader.call_args_list == [
        (("Content-Type", "application/octet-stream"),), (("If-None-Match", "*"),),
        (("Content-Length", "5"),),
    ]
    connection.endheaders.assert_called_once_with(content)
    connection.getresponse.assert_called_once_with()
    connection.close.assert_called_once_with()
    output = capsys.readouterr()
    evidence = json.loads(output.out)
    assert evidence["status"] == status
    assert evidence["code"] == ("PreconditionFailed" if status == 412 else "")
    assert evidence["request"] == {
        "original_url": True, "authorization": False, "cookie": False, "headers_preserved": True,
    }
    assert "private" not in output.out
    assert output.err == ""


def test_raw_get_preserves_complete_content_beyond_error_body_limit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    content = bytes(range(256)) * 32
    connection = Mock(spec=["putrequest", "putheader", "endheaders", "getresponse", "close"])
    response = connection.getresponse.return_value
    response.status = 200
    response.read.side_effect = io.BytesIO(content).read
    headers = {
        "ETag": '"tag"', "Content-Length": str(len(content)), "Content-Type": "application/octet-stream",
        "Content-Disposition": "attachment", "Cache-Control": "no-store",
    }
    response.getheader.side_effect = headers.get
    monkeypatch.setattr(setup_s3_runtime.http.client, "HTTPConnection", Mock(return_value=connection))
    monkeypatch.setattr(setup_s3_runtime.sys, "stdin", io.StringIO(json.dumps({
        "url": "http://umbod-runtime-s3:5000/bucket/object?X-Amz-Signature=secret",
        "method": "GET", "headers": {}, "content_base64": "",
    })))
    setup_s3_runtime.transfer()
    output = capsys.readouterr()
    evidence = json.loads(output.out)
    assert evidence["status"] == 200
    assert evidence["headers"] == headers
    assert base64.b64decode(evidence["content_base64"], validate=True) == content
    assert "secret" not in output.out
    assert output.err == ""
    connection.close.assert_called_once_with()


@pytest.mark.parametrize("forbidden_header", ["Authorization", "Cookie"])
def test_raw_transfer_rejects_credentials_without_leaking_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], forbidden_header: str,
) -> None:
    connection = Mock()
    monkeypatch.setattr(setup_s3_runtime.http.client, "HTTPConnection", Mock(return_value=connection))
    monkeypatch.setattr(setup_s3_runtime.sys, "stdin", io.StringIO(json.dumps({
        "url": "http://umbod-runtime-s3:5000/bucket?X-Amz-Signature=private-signature",
        "method": "PUT", "headers": {forbidden_header: "private-credential"}, "content_base64": "",
    })))
    setup_s3_runtime.transfer()
    connection.putrequest.assert_not_called()
    connection.close.assert_called_once_with()
    output = capsys.readouterr()
    assert json.loads(output.out) == {"error": "S3 transfer failed"}
    assert output.err == ""


@pytest.mark.parametrize("invalid_fields", [
    {},
    {"url": None},
    {"method": 1},
    {"headers": []},
    {"headers": {"Content-Type": ["private-value"]}},
    {"content_base64": 1},
])
def test_raw_transfer_reports_malformed_payload_as_sanitized_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], invalid_fields: dict[str, object],
) -> None:
    valid_payload = {
        "url": "http://umbod-runtime-s3:5000/bucket?X-Amz-Signature=private-signature",
        "method": "GET", "headers": {}, "content_base64": "",
    }
    payload = (valid_payload | invalid_fields) if invalid_fields else {}
    connection = Mock()
    monkeypatch.setattr(setup_s3_runtime.http.client, "HTTPConnection", Mock(return_value=connection))
    monkeypatch.setattr(setup_s3_runtime.sys, "stdin", io.StringIO(json.dumps(payload)))

    setup_s3_runtime.transfer()

    connection.putrequest.assert_not_called()
    connection.close.assert_called_once_with()
    output = capsys.readouterr()
    assert json.loads(output.out) == {"error": "S3 transfer failed"}
    assert output.err == ""


@pytest.fixture
def failing_transfer_connection(monkeypatch: pytest.MonkeyPatch) -> Mock:
    connection = Mock(spec=["putrequest", "putheader", "endheaders", "getresponse", "close"])
    monkeypatch.setattr(setup_s3_runtime.http.client, "HTTPConnection", Mock(return_value=connection))
    monkeypatch.setattr(setup_s3_runtime.sys, "stdin", io.StringIO(json.dumps({
        "url": "http://umbod-runtime-s3:5000/bucket?X-Amz-Signature=private-signature",
        "method": "GET", "headers": {}, "content_base64": "",
    })))
    return connection


@pytest.mark.parametrize("error_type", [OSError, http.client.BadStatusLine])
def test_raw_transfer_reports_expected_failure_without_sensitive_details(
    failing_transfer_connection: Mock, capsys: pytest.CaptureFixture[str], error_type: type[Exception],
) -> None:
    failing_transfer_connection.getresponse.side_effect = error_type("private-signature private-credential")
    setup_s3_runtime.transfer()
    failing_transfer_connection.close.assert_called_once_with()
    output = capsys.readouterr()
    assert json.loads(output.out) == {"error": "S3 transfer failed"}
    assert output.err == ""


def test_raw_transfer_exits_without_exposing_unexpected_failure_details(
    failing_transfer_connection: Mock, capsys: pytest.CaptureFixture[str],
) -> None:
    failing_transfer_connection.getresponse.side_effect = RuntimeError("private-signature private-credential")
    with pytest.raises(SystemExit) as failure:
        setup_s3_runtime.transfer()
    assert failure.value.code == "S3 transfer process failed"
    assert failure.value.__suppress_context__
    assert capsys.readouterr() == ("", "")
    failing_transfer_connection.close.assert_called_once_with()


@pytest.mark.parametrize("interrupt_type", [asyncio.CancelledError, KeyboardInterrupt])
def test_raw_transfer_propagates_interrupts_and_closes_connection(
    failing_transfer_connection: Mock, interrupt_type: type[BaseException],
) -> None:
    interrupt = interrupt_type()
    failing_transfer_connection.getresponse.side_effect = interrupt
    with pytest.raises(interrupt_type) as failure:
        setup_s3_runtime.transfer()
    assert failure.value is interrupt
    failing_transfer_connection.close.assert_called_once_with()
