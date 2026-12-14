import asyncio
import secrets
from base64 import b64encode
from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from umbod_sdk.connectors.api.http import (
    HttpBinaryRequest, HttpMultipartRequest, HttpRequest, HttpRequestBoundary, RawHttpResponse,
)


LIMIT = 1024 * 1024
PDF = "application/pdf"
TARGETS = {"api": "File service"}
CALL = {"operation": "transfer", "path": {}, "query": {}}
DOWNLOAD = {"method": "GET", "response_media_type": PDF}
BINARY = {"method": "PATCH", "request_encoding": "binary", "request_media_type": PDF}
MULTIPART = {"method": "POST", "request_encoding": "multipart", "file_fields": {"file": PDF}}
FILE = {"filename": "a.pdf", "base64": "AAH/"}
UPLOAD = {"fields": {}, "files": {"file": FILE}}
TAGS = {
    "type": "object", "additionalProperties": False, "required": ["tag"],
    "properties": {"tag": {"type": "array", "items": {"type": "string"}}},
}


class Transport:
    def __init__(self, response: RawHttpResponse | Exception) -> None:
        self.response = response
        self.requests: list[HttpRequest] = []

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    def boundary(self, operation: dict[str, Any]) -> HttpRequestBoundary:
        declaration = {"target": "api", "path": ["files"], **operation}
        return HttpRequestBoundary(targets=TARGETS, operations={"transfer": declaration}, transport=self)


@pytest.fixture
def transport() -> Transport:
    return Transport(RawHttpResponse(204, b""))


@pytest.mark.parametrize("options", [
    {"response_mode": "binary"}, {"response_mode": "binary", "response_media_type": PDF},
    {"response_media_type": PDF}, {"binary_body": "", "request_media_type": PDF},
    {"multipart_body": UPLOAD, "file_fields": {"file": PDF}},
])
def test_raw_requests_cannot_opt_into_transfers(transport: Transport, options: dict[str, Any]) -> None:
    boundary = HttpRequestBoundary(targets=TARGETS, transport=transport)
    raw = {"method": "GET", "target": "api", "path": ["files"], "query": [], "response_mode": "status"}
    post = raw | {"method": "POST", "json_body": "ok", "request_schema": {"type": "string"}}
    assert asyncio.run(boundary.dispatch(raw | options)) == {"error": "invalid_request"}
    assert asyncio.run(boundary.dispatch(post | options)) == {"error": "invalid_request"}
    assert asyncio.run(boundary.dispatch(raw | {"method": "POST"} | options)) == {"error": "invalid_request"}
    assert not transport.requests


@pytest.mark.parametrize("options", [
    {"response_mode": "binary"}, {"response_media_type": "text/plain"}, {"request_media_type": "text/plain"},
    {"media_type": "text/plain"}, {"request_encoding": "binary"}, {"boundary": "0" * 48},
    {"headers": {"Content-Type": PDF}}, {"headers": {"Content-Length": "0"}}, {"file_fields": {"file": PDF}},
    {"json_body": None}, {"form_body": {}},
])
def test_named_uploads_reject_overrides(transport: Transport, options: dict[str, Any]) -> None:
    binary = transport.boundary(BINARY)
    multipart = transport.boundary(MULTIPART)
    assert asyncio.run(binary.dispatch(CALL | {"binary_body": ""} | options)) == {"error": "invalid_request"}
    assert asyncio.run(multipart.dispatch(CALL | {"multipart_body": UPLOAD} | options)) == {"error": "invalid_request"}
    assert not transport.requests


@pytest.mark.parametrize(("operation", "body"), [
    (DOWNLOAD, {"binary_body": ""}), ({"method": "POST"}, {"multipart_body": UPLOAD}),
    (BINARY, {"multipart_body": UPLOAD}), (MULTIPART, {"binary_body": ""}),
    ({"method": "POST", "request_schema": TAGS}, {"binary_body": ""}),
    ({"method": "POST", "request_encoding": "form", "request_schema": TAGS}, {"multipart_body": UPLOAD}),
])
def test_named_calls_cannot_switch_body_contracts(
    transport: Transport, operation: dict[str, Any], body: dict[str, Any],
) -> None:
    assert asyncio.run(transport.boundary(operation).dispatch(CALL | body)) == {"error": "invalid_request"}
    assert not transport.requests


@pytest.mark.parametrize("options", [{}, {"binary_body": "", "multipart_body": UPLOAD}])
def test_exactly_one_declared_body_is_required(transport: Transport, options: dict[str, Any]) -> None:
    for operation in (BINARY, MULTIPART):
        assert asyncio.run(transport.boundary(operation).dispatch(CALL | options)) == {"error": "invalid_request"}
    assert not transport.requests


@pytest.mark.parametrize("value", [None, 42, b"AAH/", [], "AA", "AA=", "AA===", "AAH/=", "AAH_", "A A=", "AAH/\n", "é", "AB==", "AAF="])
def test_only_canonical_base64_reaches_transport(transport: Transport, value: object) -> None:
    payload = UPLOAD | {"files": {"file": FILE | {"base64": value}}}
    assert asyncio.run(transport.boundary(BINARY).dispatch(CALL | {"binary_body": value})) == {"error": "invalid_request"}
    assert asyncio.run(transport.boundary(MULTIPART).dispatch(CALL | {"multipart_body": payload})) == {"error": "invalid_request"}
    assert not transport.requests


@pytest.mark.parametrize("payload", [
    None, [], {}, {"fields": {}}, {"files": {"file": FILE}}, UPLOAD | {"boundary": "abc"},
    UPLOAD | {"fields": []}, UPLOAD | {"fields": {"extra": "text"}}, UPLOAD | {"fields": {"file": "text"}},
    UPLOAD | {"files": {}}, UPLOAD | {"files": []}, UPLOAD | {"files": {"file": FILE, "other": FILE}},
    UPLOAD | {"files": {"file": [FILE]}}, UPLOAD | {"files": {"file": {"filename": "a.pdf"}}},
    UPLOAD | {"files": {"file": {"base64": ""}}}, UPLOAD | {"files": {"file": FILE | {"media_type": "text/plain"}}},
])
def test_multipart_requires_exact_fields_and_files(transport: Transport, payload: object) -> None:
    boundary = transport.boundary(MULTIPART)
    assert asyncio.run(boundary.dispatch(CALL | {"multipart_body": payload})) == {"error": "invalid_request"}
    assert not transport.requests


@pytest.mark.parametrize("filename", [None, "", ".hidden", "-file", " file", "a/b", "a\\b", "a\r\nX: y", "a\n", 'a"b', "a[b]", "ø", "a" * 129])
def test_unsafe_filenames_never_reach_transport(transport: Transport, filename: object) -> None:
    payload = UPLOAD | {"files": {"file": FILE | {"filename": filename}}}
    boundary = transport.boundary(MULTIPART)
    assert asyncio.run(boundary.dispatch(CALL | {"multipart_body": payload})) == {"error": "invalid_request"}
    assert not transport.requests


@pytest.mark.parametrize(("fields", "error"), [
    ({}, "request_contract_mismatch"), ({"tag": "scalar"}, "request_contract_mismatch"),
    ({"tag": []}, "invalid_request"), ({"tag": [123]}, "invalid_request"), ({"tag": ["\ud800"]}, "invalid_request"),
])
def test_text_parts_obey_form_shape_and_schema(transport: Transport, fields: dict[str, Any], error: str) -> None:
    boundary = transport.boundary(MULTIPART | {"request_schema": TAGS})
    assert asyncio.run(boundary.dispatch(CALL | {"multipart_body": UPLOAD | {"fields": fields}})) == {"error": error}
    assert not transport.requests


@pytest.mark.parametrize("size", [0, 1, LIMIT])
def test_binary_limits_apply_to_decoded_not_encoded_bytes(size: int) -> None:
    data = b"\xff" * size
    encoded = b64encode(data).decode("ascii")
    transport = Transport(RawHttpResponse(201, data, content_type=PDF))
    boundary = transport.boundary(BINARY | {"response_media_type": PDF})
    result = asyncio.run(boundary.dispatch(CALL | {"binary_body": encoded}))
    assert result == {"status": 201, "body": {"kind": "binary", "media_type": PDF, "size": size, "value": encoded}}
    assert transport.requests == [HttpBinaryRequest("api", "PATCH", ("files",), (), "binary", body=data, media_type=PDF)]


@pytest.mark.parametrize("size", [LIMIT + 1, LIMIT + 3])
def test_overflow_is_rejected_with_or_without_encoded_length_growth(transport: Transport, size: int) -> None:
    encoded = b64encode(bytes(size)).decode("ascii")
    assert asyncio.run(transport.boundary(BINARY).dispatch(CALL | {"binary_body": encoded})) == {"error": "limit_exceeded"}
    assert not transport.requests


def test_multipart_limit_counts_framing_utf8_and_all_files(transport: Transport) -> None:
    files = {"first": PDF, "second": "application/octet-stream"}
    operation = MULTIPART | {"file_fields": files, "request_schema": TAGS}
    boundary = transport.boundary(operation)
    files["first"] = "text/plain"
    filename = "_" + "x" * 127

    def send(data: bytes) -> dict[str, Any]:
        payload = {
            "fields": {"tag": ["å", ""]},
            "files": {"first": FILE, "second": {"filename": filename, "base64": b64encode(data).decode("ascii")}},
        }
        return asyncio.run(boundary.dispatch(CALL | {"multipart_body": payload}))

    assert send(b"")["status"] == 204
    empty, = transport.requests
    assert isinstance(empty, HttpMultipartRequest)
    assert b"Content-Type: application/pdf\r\n" in empty.body
    capacity = LIMIT - len(empty.body)
    assert send(bytes(capacity))["status"] == 204
    assert send(bytes(capacity + 1)) == {"error": "limit_exceeded"}
    assert len(transport.requests) == 2
    full = transport.requests[1]
    assert isinstance(full, HttpMultipartRequest)
    assert len(full.body) == LIMIT


def test_repeated_text_and_files_share_the_part_limit(transport: Transport) -> None:
    boundary = transport.boundary(MULTIPART | {"request_schema": TAGS})
    tags = [""] * 63
    request = CALL | {"multipart_body": UPLOAD | {"fields": {"tag": tags}}}
    assert asyncio.run(boundary.dispatch(request))["status"] == 204
    tags.append("")
    assert asyncio.run(boundary.dispatch(request)) == {"error": "limit_exceeded"}
    assert len(transport.requests) == 1


def test_boundary_collisions_in_text_and_decoded_files_are_retried(transport: Transport, monkeypatch: pytest.MonkeyPatch) -> None:
    candidates = iter(("a" * 48, "b" * 48, "c" * 48))

    def token_hex(size: int) -> str:
        assert size == 24
        return next(candidates)

    monkeypatch.setattr(secrets, "token_hex", token_hex)
    boundary = transport.boundary(MULTIPART | {"request_schema": TAGS})
    file_data = b"\r\n--" + b"b" * 48 + b"\r\n"
    payload = {
        "fields": {"tag": ["\r\n--" + "a" * 48 + "\r\n"]},
        "files": {"file": FILE | {"base64": b64encode(file_data).decode("ascii")}},
    }
    assert asyncio.run(boundary.dispatch(CALL | {"multipart_body": payload}))["status"] == 204
    request, = transport.requests
    assert isinstance(request, HttpMultipartRequest)
    assert request.boundary == "c" * 48
    assert file_data in request.body


@pytest.mark.parametrize("content_type", [
    "", "text/plain", "application/pdfx", "application/*", "application/pdf, application/pdf",
    "application/pdf; invalid", 'application/pdf; v="unfinished', "application/pdf\r\nX: y",
])
def test_binary_success_requires_a_single_matching_content_type(content_type: str) -> None:
    response = RawHttpResponse(200, b"private", content_type=content_type, headers=(("Content-Type", PDF),))
    assert asyncio.run(Transport(response).boundary(DOWNLOAD).dispatch(CALL)) == {"error": "response_contract_mismatch"}


@pytest.mark.parametrize(("response", "error"), [
    (RawHttpResponse(302, b"private", content_type=PDF), "redirect_disallowed"),
    (RawHttpResponse(200, bytes(LIMIT + 1), content_type=PDF), "limit_exceeded"),
    (TimeoutError(), "timeout"),
])
def test_failed_downloads_do_not_return_data(response: RawHttpResponse | Exception, error: str) -> None:
    assert asyncio.run(Transport(response).boundary(DOWNLOAD).dispatch(CALL)) == {"error": error}


@pytest.mark.parametrize("status", [204, 205, 404, 500])
def test_empty_statuses_and_undeclared_errors_suppress_binary_data(status: int) -> None:
    transport = Transport(RawHttpResponse(status, b"private"))
    assert asyncio.run(transport.boundary(DOWNLOAD).dispatch(CALL)) == {"status": status, "body": {"kind": "no_content"}}


def test_binary_success_contract_does_not_replace_error_projection() -> None:
    schema = {"type": "object", "properties": {"code": {"type": "string"}}, "additionalProperties": False}
    operation = DOWNLOAD | {"error_schemas": {"422": schema}, "response_headers": ["ETag"]}
    transport = Transport(RawHttpResponse(
        422, b'{"code":"invalid","private":true}', content_type="application/json",
        headers=(("etag", "v1"), ("Set-Cookie", "private")),
    ))
    assert asyncio.run(transport.boundary(operation).dispatch(CALL)) == {
        "status": 422, "body": {"kind": "json", "value": {"code": "invalid"}}, "headers": {"ETag": "v1"},
    }
    assert transport.requests == [HttpRequest(
        "api", "GET", ("files",), (), "binary", response_headers=("ETag",), error_statuses=(422,),
    )]


@pytest.mark.parametrize(("operation", "body"), [(BINARY, {"binary_body": ""}), (MULTIPART, {"multipart_body": UPLOAD})])
def test_ambiguous_upload_failure_is_not_replayed(operation: dict[str, Any], body: dict[str, Any]) -> None:
    transport = Transport(TimeoutError())
    assert asyncio.run(transport.boundary(operation).dispatch(CALL | body)) == {"error": "outcome_unknown"}
    assert len(transport.requests) == 1


def test_transfer_payloads_are_frozen_and_hidden_in_representations() -> None:
    args = ("api", "POST", ("files",), (), "status")
    response = RawHttpResponse(200, b"private", content_type="text/private")
    for message in (
        HttpBinaryRequest(*args, body=b"private", media_type=PDF),
        HttpMultipartRequest(*args, body=b"private", boundary="a" * 48),
        response,
    ):
        assert "private" not in repr(message)
        with pytest.raises(FrozenInstanceError):
            message.body = b"changed"
