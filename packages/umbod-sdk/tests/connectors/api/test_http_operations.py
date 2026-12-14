import asyncio
from typing import Any

import pytest

from umbod_sdk.connectors.api.http import HttpFormRequest, HttpJsonRequest, HttpRequest, HttpRequestBoundary, RawHttpResponse
from umbod_sdk.connectors.api.http_operations import token_headers_by_target
from umbod_sdk.connectors.http import HttpContext


class RecordingTransport:
    def __init__(self, response: RawHttpResponse | Exception) -> None:
        self.requests: list[HttpRequest] = []
        self.response = response

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _object(**fields: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _operation(method: str) -> dict[str, Any]:
    operation: dict[str, Any] = {"target": "api", "method": method, "path": ["tickets", "{id}"]}
    if method in {"POST", "PUT", "PATCH"}:
        operation["request_schema"] = _object(ticket=_object(state={"type": "string", "const": "open"}))
    return operation


def _boundary(transport: RecordingTransport, operation: dict[str, Any]) -> HttpRequestBoundary:
    return HttpRequestBoundary(targets={"api": "Tickets"}, operations={"ticket": operation}, transport=transport)


def test_legacy_dispatch_does_not_authorize_a_different_method_than_it_sends() -> None:
    class InconsistentRequest(dict[str, Any]):
        def get(self, key: str, *args: Any) -> Any:
            if key == "method":
                return "GET"
            return super().get(key, *args)

    transport = RecordingTransport(RawHttpResponse(204, b""))
    boundary = HttpRequestBoundary(targets={"api": "Tickets"}, transport=transport)
    request = InconsistentRequest(target="api", method="DELETE", path=["tickets"], query=[], response_mode="status")
    assert asyncio.run(boundary.dispatch(request)) == {"error": "invalid_request"}
    assert not transport.requests


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_declared_headers_reach_transport_without_exposing_values_in_repr(method: str) -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    operation = _operation(method)
    operation["headers"] = {
        "X-API-Key": {"source": "token"},
        "X-Client": {"source": "token", "slot": "client_id"},
        "X-Version": {"type": "string", "const": "v1"},
        "X-View": {"type": "string", "enum": ["full", "short"]},
        "Idempotency-Key": {"type": "string"},
    }
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    options = {"json_body": {"ticket": {"state": "open"}}} if method == "PATCH" else {}
    headers = {"idempotency-key": "private", "X-VIEW": "short"}
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}, headers=headers, **options))

    assert result["status"] == 204
    request, = transport.requests
    assert request.headers == (("X-Version", "v1"), ("X-View", "short"), ("Idempotency-Key", "private"))
    assert request.token_headers == (("client_id", "X-Client"), ("default", "X-API-Key"))
    assert "private" not in repr(request)


@pytest.mark.parametrize("names", [
    [], None, "ETag", {"Link": True}, [1], ["Set-Cookie"], ["Authorization"], ["LinK"],
    ["ETag", "etag"], ["Link"] * 17,
])
def test_invalid_response_header_declarations_are_rejected(names: object) -> None:
    with pytest.raises(ValueError, match="HTTP operation"):
        _boundary(RecordingTransport(RawHttpResponse(204, b"")), _operation("GET") | {"response_headers": names})


def test_json_write_projects_only_pinned_response_headers_and_body_fields() -> None:
    names = ["LINK", "Retry-After", "eTag", "Location", "X-Total-Count"]
    operation = _operation("PATCH") | {"response_headers": names, "response_schema": _object(id={"type": "integer"})}
    headers = (("Link", "x" * 4096), ("ETAG", "v2"), ("Set-Cookie", "secret"), ("Set-Cookie", "bad\n"))
    transport = RecordingTransport(RawHttpResponse(200, b'{"id":42,"private":true}', headers=headers))
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    declared = tuple(names)
    names.clear()
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}, json_body={"ticket": {"state": "open"}}))
    assert transport.requests[0].response_headers == declared
    assert result == {
        "status": 200, "body": {"kind": "json", "value": {"id": 42}},
        "headers": {"LINK": "x" * 4096, "eTag": "v2"},
    }


@pytest.mark.parametrize(("method", "status"), [
    ("GET", 200), ("HEAD", 200), ("GET", 204), ("GET", 205), ("GET", 429), ("GET", 503),
])
def test_declared_headers_are_available_without_a_body(method: str, status: int) -> None:
    operation = _operation(method) | {"response_headers": ["Retry-After"]}
    if status != 200:
        operation["response_schema"] = _object()
    transport = RecordingTransport(RawHttpResponse(status, b"private", headers=(("retry-after", "60"),)))
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}))
    assert result == {"status": status, "body": {"kind": "no_content"}, "headers": {"Retry-After": "60"}}


@pytest.mark.parametrize("headers", [
    (("Link", "one"), ("LINK", "two")), (("Link", "x" * 4097),),
    (("Link", "bad\r\n"),), (("Link", "\t"),), (("Link", "\x7f"),), (("Link", "é"),),
])
def test_unsafe_selected_headers_fail_without_exposing_values(headers: tuple[tuple[str, str], ...]) -> None:
    transport = RecordingTransport(RawHttpResponse(200, b"", headers=headers))
    context = HttpContext(dispatch=_boundary(transport, _operation("GET") | {"response_headers": ["Link"]}).dispatch)
    assert asyncio.run(context.call("ticket", path={"id": "42"}, query={})) == {"error": "invalid_response"}


def test_transport_with_non_string_header_name_returns_invalid_response() -> None:
    transport = RecordingTransport(RawHttpResponse(200, b"", headers=((123, "value"),)))
    boundary = _boundary(transport, _operation("GET") | {"response_headers": ["Link"]})
    call = {"operation": "ticket", "path": {"id": "42"}, "query": {}}
    assert asyncio.run(boundary.dispatch(call)) == {"error": "invalid_response"}


def test_only_declared_operations_receive_a_headers_map_even_when_no_fields_match() -> None:
    transport = RecordingTransport(RawHttpResponse(200, b"", headers=(("Link", "private"),)))
    raw = HttpRequestBoundary(targets={"api": "Tickets"}, transport=transport)
    request = {"target": "api", "method": "GET", "path": ["tickets"], "query": [], "response_mode": "status"}
    expected = {"status": 200, "body": {"kind": "no_content"}}
    assert asyncio.run(raw.dispatch(request | {"response_headers": ["Link"]})) == {"error": "invalid_request"}
    assert asyncio.run(raw.dispatch(request)) == expected
    call = {"operation": "ticket", "path": {"id": "42"}, "query": {}}
    assert asyncio.run(_boundary(transport, _operation("GET")).dispatch(call)) == expected
    declared = _boundary(transport, _operation("GET") | {"response_headers": ["ETag"]})
    assert asyncio.run(declared.dispatch(call)) == expected | {"headers": {}}


@pytest.mark.parametrize("schemas", [
    None, [], {}, {"40": _object()}, {"399": _object()}, {"600": _object()}, {"4xx": _object()}, {"404 ": _object()},
    {"0404": _object()}, {"4０4": _object()}, {"404": {"type": "object"}}, {"404": {"$ref": "#"}},
    {"404": {"type": "string", "const": "x" * 16384}}, {str(i): _object() for i in range(400, 417)},
])
def test_invalid_error_schemas_are_rejected(schemas: object) -> None:
    with pytest.raises(ValueError, match="HTTP operation"):
        _boundary(RecordingTransport(RawHttpResponse(204, b"")), _operation("GET") | {"error_schemas": schemas})


def test_head_cannot_declare_error_bodies() -> None:
    with pytest.raises(ValueError, match="HTTP operation"):
        _boundary(RecordingTransport(RawHttpResponse(204, b"")), _operation("HEAD") | {"error_schemas": {"404": _object()}})


def test_error_schema_size_limit_is_per_status() -> None:
    schemas = {str(i): {"type": "string", "const": "x" * 1100} for i in range(400, 416)}
    transport = RecordingTransport(RawHttpResponse(204, b""))
    context = HttpContext(dispatch=_boundary(transport, _operation("GET") | {"error_schemas": schemas}).dispatch)
    asyncio.run(context.call("ticket", path={"id": "42"}, query={}))
    assert transport.requests[0].error_statuses == tuple(range(400, 416))


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_error_body_is_selected_and_projected_by_pinned_status(method: str) -> None:
    schemas = {"599": _object(errors={"type": "array", "items": _object(code={"type": "string"})}), "400": _object()}
    operation = _operation(method) | {"error_schemas": schemas, "response_headers": ["Retry-After"]}
    if method == "GET":
        operation["response_schema"] = _object(id={"type": "integer"})
    body = b'{"errors":[{"code":"busy","secret":true}],"private":1}'
    transport = RecordingTransport(RawHttpResponse(599, body, headers=(("retry-after", "5"), ("Set-Cookie", "private"))))
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    schemas.clear()
    options = {"json_body": {"ticket": {"state": "open"}}} if method == "PATCH" else {}
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}, **options))
    assert transport.requests[0].error_statuses == (400, 599)
    assert result == {
        "status": 599, "body": {"kind": "json", "value": {"errors": [{"code": "busy"}]}},
        "headers": {"Retry-After": "5"},
    }


@pytest.mark.parametrize(("status", "body", "expected"), [
    (400, b"private", {"error": "invalid_response"}),
    (400, b'{"code":"private"}', {"error": "response_contract_mismatch"}),
    pytest.param(400, b"x" * (1024 * 1024 + 1), {"error": "limit_exceeded"}, id="oversized"),
    (401, b"private", {"status": 401, "body": {"kind": "no_content"}}),
    (302, b"private", {"error": "redirect_disallowed"}),
    (200, b"private", {"status": 200, "body": {"kind": "no_content"}}),
])
def test_only_matching_error_bodies_are_decoded(status: int, body: bytes, expected: dict[str, Any]) -> None:
    operation = _operation("GET") | {"error_schemas": {"400": _object(code={"type": "integer"})}}
    transport = RecordingTransport(RawHttpResponse(status, body))
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    assert asyncio.run(context.call("ticket", path={"id": "42"}, query={})) == expected


def test_raw_requests_cannot_opt_in_to_error_bodies() -> None:
    transport = RecordingTransport(RawHttpResponse(409, b'{"private":true}'))
    boundary = HttpRequestBoundary(targets={"api": "Tickets"}, transport=transport)
    request = {"target": "api", "method": "GET", "path": ["tickets"], "query": [], "response_mode": "status"}
    for override in ({"error_schemas": {"409": _object()}}, {"error_statuses": [409]}):
        assert asyncio.run(boundary.dispatch(request | override)) == {"error": "invalid_request"}
    assert not transport.requests
    assert asyncio.run(boundary.dispatch(request)) == {"status": 409, "body": {"kind": "no_content"}}
    assert transport.requests[0].error_statuses == ()


def test_token_headers_are_scoped_to_target_and_opted_in_operations() -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    protected = _operation("GET") | {"headers": {"X-Client": {"source": "token"}}}
    operations = {
        "protected": protected,
        "other": _operation("GET") | {"headers": {
            "X-Client": {"source": "token", "slot": "default"},
            "X-API-Key": {"source": "token", "slot": "api_key"},
        }},
        "public": _operation("GET") | {"headers": {"X-Version": {"type": "string", "const": "v1"}}},
        "second": _operation("GET") | {"target": "two", "headers": {
            "x-client": {"type": "string"}, "X-API-Key": {"source": "token"},
        }},
    }
    boundary = HttpRequestBoundary(targets={"api": "Tickets", "two": "Items"}, operations=operations, transport=transport)
    context = HttpContext(dispatch=boundary.dispatch)
    for operation in ("protected", "public"):
        asyncio.run(context.call(operation, path={"id": "42"}, query={}))

    assert token_headers_by_target(operations) == {
        "api": {"default": "X-Client", "api_key": "X-API-Key"},
        "two": {"default": "X-API-Key"},
    }
    assert [(r.token_headers, r.headers) for r in transport.requests] == [
        ((("default", "X-Client"),), ()), ((), (("X-Version", "v1"),)),
    ]


def test_slot_limit_applies_across_operations_on_one_target() -> None:
    operations = {
        f"op_{index}": _operation("GET") | {"headers": {
            f"X-{index}": {"source": "token", "slot": f"slot_{index}"},
        }}
        for index in range(16)
    }
    transport = RecordingTransport(RawHttpResponse(204, b""))
    HttpRequestBoundary(targets={"api": "Tickets"}, operations=operations, transport=transport)
    operations["extra"] = _operation("GET") | {"headers": {"X-Extra": {"source": "token"}}}
    with pytest.raises(ValueError, match="16 token slots"):
        HttpRequestBoundary(targets={"api": "Tickets"}, operations=operations, transport=transport)


@pytest.mark.parametrize("slot", ["", "A", "_key", "1key", "a-b", "aé", "a" * 65, None, 1, []])
def test_invalid_token_slots_are_rejected(slot: object) -> None:
    operation = _operation("GET") | {"headers": {"X-Client": {"source": "token", "slot": slot}}}
    with pytest.raises(ValueError, match="HTTP operation"):
        _boundary(RecordingTransport(RawHttpResponse(204, b"")), operation)


@pytest.mark.parametrize("headers", [
    {"X-Other": {"source": "token"}},
    {"X-Client": {"source": "token", "slot": "other"}},
    {"x-client": {"source": "token", "slot": "other"}},
    {"x-client": {"source": "token"}},
    {"X-CLIENT": {"type": "string"}},
    {"x-client": {"type": "string", "const": "fixed"}},
])
def test_conflicting_token_mappings_for_one_target_are_rejected(headers: dict[str, Any]) -> None:
    operations = {
        "first": _operation("GET") | {"headers": headers},
        "second": _operation("GET") | {"headers": {"X-Client": {"source": "token"}}},
    }
    with pytest.raises(ValueError, match="token header"):
        HttpRequestBoundary(targets={"api": "Tickets"}, operations=operations, transport=RecordingTransport(RawHttpResponse(204, b"")))


@pytest.mark.parametrize("headers", [
    [], {"X-View": "value"}, {"X-View": {"type": "number"}}, {"X-View": {"const": "fixed"}},
    {"X-View": {"type": "string", "extra": True}},
    {"X-View": {"type": "string", "enum": ["full"], "const": "full"}},
    {"X-View": {"type": "string", "enum": []}},
    {"X-View": {"type": "string", "enum": ["full", "full"]}},
    {"X-View": {"type": "string", "enum": ["full", "bad\r\n"]}},
    {"X-View": {"type": "string", "const": "bad\n"}},
    {"X-View": {"type": "string"}, "x-view": {"type": "string"}},
    {"X-View": {"source": "token", "type": "string"}},
    {"X-View": {"source": "other"}},
    {"X-API-Key": {"type": "string"}},
    {"Authorization": {"source": "token"}},
    {"Authorization": {"source": "token", "slot": "key"}},
    {"X-Client": {"source": "token", "slot": "key", "extra": True}},
    {"X-One": {"source": "token"}, "X-Two": {"source": "token"}},
    {f"X-{index}": {"type": "string"} for index in range(17)},
])
def test_invalid_header_declarations_are_rejected(headers: object) -> None:
    with pytest.raises(ValueError, match="HTTP operation"):
        _boundary(RecordingTransport(RawHttpResponse(204, b"")), _operation("GET") | {"headers": headers})


@pytest.mark.parametrize("options", [
    {}, {"headers": []}, {"headers": {"X-View": 1}}, {"headers": {"x-view": "FULL"}},
    {"headers": {"X-View": "full", "x-view": "full"}},
    {"headers": {"X-View": "full", "X-Other": "value"}},
    {"headers": {"X-View": "full", "x-version": "1"}},
    {"headers": {"X-View": "full", "x-client": "value"}},
    {"headers": {"X-View": "full"}, "token_header": "X-Other"},
    {"headers": {"X-View": "full"}, "token_headers": [["client", "X-Other"]]},
])
def test_invalid_header_arguments_never_reach_transport(options: dict[str, Any]) -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    operation = _operation("GET")
    operation["headers"] = {
        "X-View": {"type": "string", "enum": ["full"]},
        "X-Version": {"type": "string", "const": "1"},
        "X-Client": {"source": "token"},
    }
    call = {"operation": "ticket", "path": {"id": "42"}, "query": {}} | options
    assert asyncio.run(_boundary(transport, operation).dispatch(call)) == {"error": "invalid_request"}
    assert not transport.requests


def test_dynamic_string_headers_cannot_contain_line_breaks() -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    operation = _operation("GET") | {"headers": {"X-View": {"type": "string"}}}
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}, headers={"X-View": "bad\nvalue"}))
    assert result == {"error": "invalid_request"}
    assert not transport.requests


def test_repeated_values_share_one_query_pair_limit() -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    operation = _operation("GET")
    operation["query_schema"] = _object(label={"type": "array", "items": {"type": "string"}}, sort={"type": "string"})
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={"label": ["x"] * 32, "sort": "id"}))
    assert result == {"error": "limit_exceeded"}
    assert not transport.requests


def _form_operation(method: str) -> dict[str, Any]:
    return _operation(method) | {
        "request_encoding": "form",
        "request_schema": _object(
            name={"type": "string", "enum": ["", "a&b"]},
            **{"t ag": {"type": "array", "items": {"type": "string"}}},
        ),
    }


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
def test_form_preserves_supplied_order_repeats_and_operation_metadata(method: str) -> None:
    transport = RecordingTransport(RawHttpResponse(409, b'{"code":"busy","extra":1}', headers=(("ETag", "v2"),)))
    operation = _form_operation(method) | {
        "headers": {"X-Version": {"type": "string", "const": "1"}, "X-Client": {"source": "token"}},
        "response_headers": ["ETag"], "error_schemas": {"409": _object(code={"type": "string"})},
    }
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    form = {"t ag": ["a b", "ø+/%=", ""], "name": "a&b"}
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}, form_body=form))
    assert "a%26b" not in repr(transport.requests)
    assert transport.requests == [HttpFormRequest(
        "api", method, ("tickets", "42"), (), "status", b"t+ag=a+b&t+ag=%C3%B8%2B%2F%25%3D&t+ag=&name=a%26b",
        headers=(("X-Version", "1"),), token_headers=(("default", "X-Client"),),
        response_headers=("ETag",), error_statuses=(409,),
    )]
    assert result == {"status": 409, "body": {"kind": "json", "value": {"code": "busy"}}, "headers": {"ETag": "v2"}}


@pytest.mark.parametrize(("encoding", "body", "expected"), [
    ("form", {"form_body": {}}, HttpFormRequest("api", "POST", ("tickets", "42"), (), "status", b"")),
    ("json", {"json_body": {}}, HttpJsonRequest("api", "POST", ("tickets", "42"), (), "status", b"{}")),
])
def test_explicit_encoding_of_empty_objects(encoding: str, body: dict[str, Any], expected: HttpRequest) -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    operation = _operation("POST") | {"request_encoding": encoding, "request_schema": _object()}
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    asyncio.run(context.call("ticket", path={"id": "42"}, query={}, **body))
    assert transport.requests == [expected]


@pytest.mark.parametrize("override", [
    {"method": "GET"}, {"method": "HEAD"}, {"method": "DELETE"},
    {"request_encoding": "FORM"}, {"request_encoding": "json "}, {"request_encoding": None},
    {"request_encoding": []}, {"request_schema": {"type": "string"}},
    {"request_schema": _object(**{"": {"type": "string"}})},
    {"request_schema": _object() | {"additionalProperties": True}},
    {"request_schema": _object(nested=_object())},
    {"request_schema": _object(count={"type": "integer"})},
    {"request_schema": _object(items={"type": "array", "items": {"type": "number"}})},
])
def test_invalid_form_declarations_are_rejected(override: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="ticket"):
        _boundary(RecordingTransport(RawHttpResponse(204, b"")), _form_operation("POST") | override)


@pytest.mark.parametrize("encoding", ["form", "json"])
def test_explicit_encoding_requires_a_schema(encoding: str) -> None:
    operation = _operation("GET") | {"method": "POST", "request_encoding": encoding}
    with pytest.raises(ValueError, match="ticket"):
        _boundary(RecordingTransport(RawHttpResponse(204, b"")), operation)


@pytest.mark.parametrize("options", [
    {}, {"json_body": {}}, {"form_body": {}, "json_body": {}}, {"form_body": {}, "request_encoding": "form"},
    {"form_body": None}, {"form_body": []}, {"form_body": {}}, {"form_body": {"name": "", "t ag": []}},
    {"form_body": {"name": "", "t ag": [1]}}, {"form_body": {"name": "", "t ag": ["\ud800"]}},
    {"form_body": {"name": "wrong", "t ag": ["x"]}}, {"form_body": {"name": "", "t ag": ["x"], "extra": ""}},
])
def test_host_rejects_invalid_form_calls_before_transport(options: dict[str, Any]) -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    call = {"operation": "ticket", "path": {"id": "42"}, "query": {}} | options
    result = asyncio.run(_boundary(transport, _form_operation("PUT")).dispatch(call))
    assert result["error"] in {"invalid_request", "request_contract_mismatch"}
    assert not transport.requests


def test_form_body_cannot_be_used_for_json_bodyless_or_raw_requests() -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    call = {"operation": "ticket", "path": {"id": "42"}, "query": {}, "form_body": {}}
    for operation in (_operation("GET"), _operation("POST") | {"request_schema": _object()}):
        assert asyncio.run(_boundary(transport, operation).dispatch(call)) == {"error": "invalid_request"}
    raw = HttpRequestBoundary(targets={"api": "Tickets"}, transport=transport)
    request = {"method": "POST", "target": "api", "path": ["tickets"], "query": [], "response_mode": "status"}
    assert asyncio.run(raw.dispatch(request | {"form_body": {}, "request_schema": _object()})) == {"error": "invalid_request"}
    assert not transport.requests


def test_form_pair_limit_includes_repeated_and_scalar_fields() -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    context = HttpContext(dispatch=_boundary(transport, _form_operation("POST")).dispatch)
    form = {"name": "", "t ag": [""] * 63}
    assert asyncio.run(context.call("ticket", path={"id": "42"}, query={}, form_body=form))["status"] == 204
    form["t ag"] = [""] * 64
    assert asyncio.run(context.call("ticket", path={"id": "42"}, query={}, form_body=form)) == {"error": "limit_exceeded"}
    assert len(transport.requests) == 1


def test_form_limit_counts_encoded_bytes_and_separators() -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    context = HttpContext(dispatch=_boundary(transport, _form_operation("POST")).dispatch)
    escapes, remainder = divmod(1024 * 1024 - len(b"name=&t+ag="), 3)
    value = "/" * escapes + "x" * remainder
    form = {"name": "", "t ag": [value]}
    assert asyncio.run(context.call("ticket", path={"id": "42"}, query={}, form_body=form))["status"] == 204
    form["t ag"] = [value + "x"]
    assert asyncio.run(context.call("ticket", path={"id": "42"}, query={}, form_body=form)) == {"error": "limit_exceeded"}
    request, = transport.requests
    assert isinstance(request, HttpFormRequest)
    assert len(request.body) == 1024 * 1024


def test_form_limit_counts_percent_expansion_of_each_repeated_key() -> None:
    key = "/" * 6000
    operation = _form_operation("POST")
    operation["request_schema"] = _object(**{key: {"type": "array", "items": {"type": "string"}}})
    transport = RecordingTransport(RawHttpResponse(204, b""))
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}, form_body={key: [""] * 64}))
    assert result == {"error": "limit_exceeded"}
    assert not transport.requests


def test_form_transport_failure_is_not_retried() -> None:
    transport = RecordingTransport(TimeoutError())
    context = HttpContext(dispatch=_boundary(transport, _form_operation("PATCH")).dispatch)
    form = {"name": "", "t ag": ["x"]}
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}, form_body=form))
    assert result == {"error": "outcome_unknown"}
    assert len(transport.requests) == 1


def test_empty_operations_cannot_enable_legacy_access() -> None:
    with pytest.raises(ValueError, match="http_operations"):
        HttpRequestBoundary(targets={"api": "Tickets"}, operations={}, transport=RecordingTransport(RawHttpResponse(204, b"")))


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
def test_write_without_request_schema_sends_no_body(method: str) -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    operation = {"target": "api", "method": method, "path": ["tickets", "{id}", "close"]}
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}))
    assert result == {"status": 204, "body": {"kind": "no_content"}}
    assert transport.requests == [HttpRequest("api", method, ("tickets", "42", "close"), (), "status")]


@pytest.mark.parametrize(("declaration", "options"), [
    ({"request_schema": _object()}, {}),
    ({}, {"json_body": None}),
    ({}, {"json_body": {}}),
])
def test_write_rejects_missing_or_undeclared_body(declaration: dict[str, Any], options: dict[str, Any]) -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    operation = {"target": "api", "method": "POST", "path": ["tickets", "{id}"], **declaration}
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    assert asyncio.run(context.call("ticket", path={"id": "42"}, query={}, **options)) == {"error": "invalid_request"}
    assert not transport.requests


@pytest.mark.parametrize("method", ["GET", "HEAD", "DELETE", "POST", "PUT", "PATCH"])
def test_host_resolves_named_operation_with_repeated_query_values(method: str) -> None:
    transport = RecordingTransport(RawHttpResponse(200, b"private"))
    operation = _operation(method)
    operation["query_schema"] = _object(label={"type": "array", "items": {"type": "string"}})
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    operation["path"][0] = "changed"
    args = ("api", method, ("tickets", "42"), (("label", "one"), ("label", "two")), "status")
    options: dict[str, Any] = {}
    expected = HttpRequest(*args)
    if method in {"POST", "PUT", "PATCH"}:
        options["json_body"] = {"ticket": {"state": "open"}}
        expected = HttpJsonRequest(*args, b'{"ticket":{"state":"open"}}')
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={"label": ["one", "two"]}, **options))
    assert result == {"status": 200, "body": {"kind": "no_content"}}
    assert transport.requests == [expected]


@pytest.mark.parametrize("override", [
    {"target": "other"}, {"method": "TRACE"}, {"method": "HEAD", "response_schema": {"type": "string"}},
    {"headers": {}}, {"path": [".."]}, {"path": ["prefix{id}"]}, {"path": ["{bad-id}"]},
    {"method": "PUT", "request_schema": None}, {"request_schema": {"type": "string"}}, {"response_schema": {"type": "object"}},
    {"response_schema": _object(nested={"type": "array"})}, {"response_schema": {"$ref": "#/x"}},
    {"query_schema": _object(count={"type": "integer"})}, {"response_schema": {"type": "string", "pattern": "x"}},
])
def test_invalid_declaration_is_rejected_before_use(override: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="ticket"):
        _boundary(RecordingTransport(RawHttpResponse(204, b"")), _operation("GET") | override)


@pytest.mark.parametrize("override", [
    {"operation": "unknown"}, {"response_headers": ["Link"]}, {"method": "GET"}, {"target": "api"}, {"response_schema": {}},
    {"headers": {"X-View": "full"}}, {"token_header": "X-API-Key"},
    {"error_schemas": {"409": _object()}}, {"error_statuses": [409]},
    {"path": {}}, {"path": {"id": "../other"}}, {"path": {"id": "a%2fb"}}, {"path": {"id": "42", "x": "x"}},
    {"query": {"extra": "x"}}, {"query": {}}, {"query": {"view": ["mine"]}},
    {"json_body": {"ticket": {"state": "open", "extra": True}}}, {"json_body": {"ticket": {"state": "closed"}}},
])
def test_forged_or_out_of_contract_calls_never_reach_transport(override: dict[str, Any]) -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    operation = _operation("PATCH") | {"query_schema": _object(view={"type": "string"})}
    call = {"operation": "ticket", "path": {"id": "42"}, "query": {"view": "mine"}, "json_body": {"ticket": {"state": "open"}}}
    result = asyncio.run(_boundary(transport, operation).dispatch(call | override))
    assert result.keys() == {"error"}
    assert not transport.requests


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_raw_requests_cannot_bypass_named_operations(method: str) -> None:
    transport = RecordingTransport(RawHttpResponse(204, b""))
    raw = {"method": method, "target": "api", "path": ["tickets"], "query": [], "response_mode": "status"}
    if method == "POST":
        raw.update(json_body={}, request_schema=_object())
    assert asyncio.run(_boundary(transport, _operation("GET")).dispatch(raw)) == {"error": "policy_denied"}
    assert not transport.requests


@pytest.mark.parametrize(("body", "expected"), [
    (b'{"tickets":[{"id":42,"private":true}],"hidden":1}', {"status": 200, "body": {"kind": "json", "value": {"tickets": [{"id": 42}]}}}),
    (b'{"tickets":[{"private":true}]}', {"error": "response_contract_mismatch"}),
    (b'{"tickets":[{"id":{"secret":1}}]}', {"error": "response_contract_mismatch"}),
])
def test_projection_removes_undeclared_fields_before_returning_to_guest(body: bytes, expected: dict[str, Any]) -> None:
    transport = RecordingTransport(RawHttpResponse(200, body))
    operation = _operation("GET")
    operation["response_schema"] = _object(tickets={"type": "array", "items": _object(id={"type": "integer"})})
    context = HttpContext(dispatch=_boundary(transport, operation).dispatch)
    assert asyncio.run(context.call("ticket", path={"id": "42"}, query={})) == expected


@pytest.mark.parametrize("method", ["DELETE", "PUT", "PATCH", "POST"])
@pytest.mark.parametrize("error", [TimeoutError, RuntimeError])
def test_failed_writes_have_unknown_outcomes_and_are_never_retried(method: str, error: type[Exception]) -> None:
    transport = RecordingTransport(error())
    context = HttpContext(dispatch=_boundary(transport, _operation(method)).dispatch)
    options = {} if method == "DELETE" else {"json_body": {"ticket": {"state": "open"}}}
    result = asyncio.run(context.call("ticket", path={"id": "42"}, query={}, **options))
    assert result == {"error": "outcome_unknown"}
    assert len(transport.requests) == 1
