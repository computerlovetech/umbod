import base64
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from math import isfinite
from typing import Any, Protocol, TypedDict, Unpack
from urllib.parse import urlencode

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from referencing import Registry
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012

from umbod_sdk.connectors.api.http_binary import MAX_BODY_BYTES as _MAX_BODY_BYTES, decode_binary, matches_content_type
from umbod_sdk.connectors.api.http_errors import HttpBoundaryError as _BoundaryError
from umbod_sdk.connectors.api.http_headers import project_response_headers
from umbod_sdk.connectors.api.http_multipart import encode_multipart
from umbod_sdk.connectors.api.http_operations import (
    BODY_METHODS, MAX_QUERY_PAIRS, OPERATION_METHODS, WRITE_METHODS, QueryLimitExceeded,
    ResolvedHeaders, project_response, resolve_operation, validate_http_operations,
)
from umbod_sdk.connectors.api.http_path import checked_path
from umbod_sdk.connectors.declaration import is_http_target_id

__all__ = [
    "HttpBinaryRequest",
    "HttpFormRequest",
    "HttpMultipartRequest",
    "HttpJsonRequest",
    "HttpPolicyDenied",
    "HttpPostRequest",
    "HttpRequest",
    "HttpRequestBoundary",
    "HttpTransport",
    "RawHttpResponse",
]

_REQUEST_FIELDS = frozenset({"target", "method", "path", "query", "response_mode"})
_MAX_FORM_PAIRS = 64
_RAW_METHODS = frozenset({"GET", "POST"})
_MAX_QUERY_BYTES = 4 * 1024
_MAX_SCHEMA_BYTES = 16 * 1024
_UNSUPPORTED_SCHEMA_KEYWORDS = frozenset({"pattern", "patternProperties"})
_DIALECT = "https://json-schema.org/draft/2020-12/schema"


@dataclass(frozen=True)
class HttpRequest:
    target: str
    method: str
    path: tuple[str, ...]
    query: tuple[tuple[str, str], ...]
    response_mode: str
    headers: tuple[tuple[str, str], ...] = field(default=(), kw_only=True, repr=False)
    token_headers: tuple[tuple[str, str], ...] = field(default=(), kw_only=True)
    response_headers: tuple[str, ...] = field(default=(), kw_only=True)
    error_statuses: tuple[int, ...] = field(default=(), kw_only=True)


@dataclass(frozen=True)
class HttpJsonRequest(HttpRequest):
    body: bytes


HttpPostRequest = HttpJsonRequest


@dataclass(frozen=True)
class HttpFormRequest(HttpRequest):
    body: bytes = field(repr=False)


@dataclass(frozen=True)
class HttpBinaryRequest(HttpRequest):
    body: bytes = field(repr=False)
    media_type: str


@dataclass(frozen=True)
class HttpMultipartRequest(HttpRequest):
    body: bytes = field(repr=False)
    boundary: str


@dataclass(frozen=True)
class RawHttpResponse:
    status: int
    body: bytes = field(repr=False)
    content_type: str = field(default="", kw_only=True, repr=False)
    headers: tuple[tuple[str, str], ...] = field(default=(), kw_only=True, repr=False)


class HttpTransport(Protocol):
    async def send(self, request: HttpRequest) -> RawHttpResponse: ...


class HttpPolicyDenied(RuntimeError):
    pass


class _BoundaryOptions(TypedDict, total=False):
    operations: dict[str, dict[str, Any]]


class HttpRequestBoundary:
    def __init__(
        self, *, targets: Mapping[str, object], transport: HttpTransport,
        **options: Unpack[_BoundaryOptions],
    ) -> None:
        if options.keys() - {"operations"}:
            raise TypeError("Unexpected HTTP boundary option")
        self._operations = _copy_json(options.get("operations", {}))
        if "operations" in options:
            validate_http_operations(self._operations, targets)
        self._declared_targets = frozenset(targets)
        self._transport = transport

    async def dispatch(self, request: object) -> dict[str, Any]:
        try:
            if not isinstance(request, Mapping):
                raise _BoundaryError("invalid_request")
            error_schemas: dict[int, dict[str, Any]] = {}
            if self._operations:
                name = request.get("operation")
                if not isinstance(name, str) or name not in self._operations:
                    raise _BoundaryError("policy_denied")
                operation = self._operations[name]
                error_schemas = {int(key): schema for key, schema in operation.get("error_schemas", {}).items()}
                try:
                    request, headers = resolve_operation(operation, request)
                except QueryLimitExceeded:
                    raise _BoundaryError("limit_exceeded") from None
                except (ValueError, TypeError, RecursionError):
                    raise _BoundaryError("invalid_request") from None
            else:
                request = dict(request)
                headers = ResolvedHeaders((), (), ())
            outgoing = _prepare_request(
                request, headers, named=bool(self._operations), error_statuses=tuple(sorted(error_schemas)),
            )
            if outgoing.target not in self._declared_targets:
                raise _BoundaryError("unknown_target")
            decode_body = _body_decoder(outgoing, request, project=bool(self._operations))
            response = await self._send(_attach_request_body(outgoing, request))
            return _response_result(response, decode_body, outgoing.response_headers, error_schemas)
        except _BoundaryError as error:
            return {"error": error.code}

    async def _send(self, request: HttpRequest) -> RawHttpResponse:
        try:
            return await self._transport.send(request)
        except HttpPolicyDenied:
            raise _BoundaryError("policy_denied") from None
        except TimeoutError:
            raise _BoundaryError("outcome_unknown" if request.method in WRITE_METHODS else "timeout") from None
        except Exception:
            raise _BoundaryError("outcome_unknown" if request.method in WRITE_METHODS else "transport_error") from None


def _prepare_request(
    fields: Mapping[object, object], headers: ResolvedHeaders, *, named: bool, error_statuses: tuple[int, ...]
) -> HttpRequest:
    mode = fields.get("response_mode")
    target = fields.get("target")
    modes = ("json", "status", "binary") if named else ("json", "status")
    if not isinstance(mode, str) or mode not in modes:
        raise _BoundaryError("invalid_request")
    method = fields.get("method")
    methods = OPERATION_METHODS if named else _RAW_METHODS
    if type(method) is not str or method not in methods:
        raise _BoundaryError("invalid_request")
    if not named:
        expected = _REQUEST_FIELDS | {"response_schema"} if mode == "json" else _REQUEST_FIELDS
        if method in BODY_METHODS:
            expected = expected | {"json_body", "request_schema"}
        if set(fields) != expected:
            raise _BoundaryError("invalid_request")
    if not isinstance(target, str) or not is_http_target_id(target):
        raise _BoundaryError("invalid_request")
    return HttpRequest(
        target, method, _path(fields["path"]), _query(fields["query"]), mode,
        headers=headers.pairs, token_headers=headers.token_headers, response_headers=headers.response_headers,
        error_statuses=error_statuses,
    )


def _attach_request_body(request: HttpRequest, fields: Mapping[str, Any]) -> HttpRequest:
    if "binary_body" in fields:
        body = decode_binary(fields["binary_body"], _MAX_BODY_BYTES)
        return HttpBinaryRequest(**vars(request), body=body, media_type=fields["request_media_type"])
    if "multipart_body" in fields:
        body, boundary = encode_multipart(fields["multipart_body"], fields["file_fields"], fields.get("request_schema", {}))
        return HttpMultipartRequest(**vars(request), body=body, boundary=boundary)
    if "request_schema" not in fields:
        return request
    validator = _schema_validator(fields["request_schema"])
    if "form_body" in fields:
        request_type = HttpFormRequest
        payload = fields["form_body"]
        body = _encode_form(payload)
    else:
        request_type = HttpJsonRequest
        try:
            payload = _copy_json(fields["json_body"])
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except RecursionError, TypeError, ValueError:
            raise _BoundaryError("invalid_request") from None
        if len(body) > _MAX_BODY_BYTES:
            raise _BoundaryError("limit_exceeded")
    try:
        validator.validate(payload)
    except ArithmeticError, RecursionError, Unresolvable, ValidationError, ValueError:
        raise _BoundaryError("request_contract_mismatch") from None
    return request_type(**vars(request), body=body)


def _encode_form(payload: object) -> bytes:
    if type(payload) is not dict:
        raise _BoundaryError("invalid_request")
    pairs: list[bytes] = []
    size = 0
    for key, value in payload.items():
        values = value if type(value) is list else [value]
        if type(key) is not str or not key or not values:
            raise _BoundaryError("invalid_request")
        if len(pairs) + len(values) > _MAX_FORM_PAIRS:
            raise _BoundaryError("limit_exceeded")
        if size + (len(key) + 1) * len(values) > _MAX_BODY_BYTES:
            raise _BoundaryError("limit_exceeded")
        for item in values:
            if type(item) is not str:
                raise _BoundaryError("invalid_request")
            if pairs:
                size += 1
            if size + len(key) + len(item) + 1 > _MAX_BODY_BYTES:
                raise _BoundaryError("limit_exceeded")
            try:
                pair = urlencode([(key, item)]).encode("ascii")
            except UnicodeError:
                raise _BoundaryError("invalid_request") from None
            size += len(pair)
            if size > _MAX_BODY_BYTES:
                raise _BoundaryError("limit_exceeded")
            pairs.append(pair)
    return b"&".join(pairs)


def _path(value: object) -> tuple[str, ...]:
    try:
        return checked_path(value)
    except ValueError as error:
        raise _BoundaryError(str(error)) from None


def _query(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise _BoundaryError("invalid_request")
    if len(value) > MAX_QUERY_PAIRS:
        raise _BoundaryError("limit_exceeded")
    pairs: list[tuple[str, str]] = []
    size = max(0, len(value) - 1)
    for pair in value:
        if not isinstance(pair, list) or len(pair) != 2:
            raise _BoundaryError("invalid_request")
        key, item = pair
        if not isinstance(key, str) or not key or not isinstance(item, str):
            raise _BoundaryError("invalid_request")
        if size + len(key) + len(item) + 1 > _MAX_QUERY_BYTES:
            raise _BoundaryError("limit_exceeded")
        try:
            size += len(urlencode([(key, item)]))
        except UnicodeError:
            raise _BoundaryError("invalid_request") from None
        if size > _MAX_QUERY_BYTES:
            raise _BoundaryError("limit_exceeded")
        pairs.append((key, item))
    return tuple(pairs)


def _body_decoder(
    request: HttpRequest, fields: Mapping[str, Any], *, project: bool
) -> Callable[[RawHttpResponse], dict[str, Any]]:
    if request.response_mode == "status":
        return _no_content
    if request.response_mode == "binary":
        return partial(_binary_body, media_type=fields["response_media_type"])
    validator = _schema_validator(fields["response_schema"])
    return partial(_json_body, validator=validator, project=project)


def _schema_validator(value: object) -> Draft202012Validator:
    if not isinstance(value, dict) or not value:
        raise _BoundaryError("invalid_request")
    try:
        schema = _copy_json(value)
        schema_size = len(json.dumps(schema, ensure_ascii=False).encode("utf-8"))
    except RecursionError, TypeError, ValueError:
        raise _BoundaryError("invalid_request") from None
    if schema_size > _MAX_SCHEMA_BYTES:
        raise _BoundaryError("limit_exceeded")
    try:
        Draft202012Validator.check_schema(schema)
        registry: Registry[Any] = Registry()
        _check_schema_resources(schema, registry)
        return Draft202012Validator(schema, registry=registry)
    except (
        ArithmeticError,
        RecursionError,
        SchemaError,
        Unresolvable,
        ValueError,
        TypeError,
    ):
        raise _BoundaryError("invalid_request") from None


def _check_schema_resources(schema: dict[str, Any], registry: Registry[Any]) -> None:
    root = DRAFT202012.create_resource(schema)
    pending = [(root, registry.resolver_with_root(root))]
    references = []
    schema_nodes: set[int] = set()
    while pending:
        resource, resolver = pending.pop()
        contents = resource.contents
        schema_nodes.add(id(contents))
        if isinstance(contents, bool):
            continue
        if _UNSUPPORTED_SCHEMA_KEYWORDS.intersection(contents):
            raise ValueError
        if contents.get("$schema", _DIALECT) not in (_DIALECT, _DIALECT + "#"):
            raise ValueError
        for key in ("$ref", "$dynamicRef"):
            if key in contents:
                references.append((contents[key], resolver))
        for child in DRAFT202012.subresources_of(contents):
            subresource = DRAFT202012.create_resource(child)
            pending.append((subresource, resolver.in_subresource(subresource)))
    for reference, resolver in references:
        if id(resolver.lookup(reference).contents) not in schema_nodes:
            raise ValueError


def _copy_json(value: object) -> Any:
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is str:
        value.encode("utf-8")
        return value
    if type(value) is float and isfinite(value):
        return value
    if type(value) is list:
        return [_copy_json(item) for item in value]
    if type(value) is dict:
        copied: dict[str, Any] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError
            key.encode("utf-8")
            copied[key] = _copy_json(item)
        return copied
    raise ValueError


def _response_result(
    response: RawHttpResponse, decode_body: Callable[[RawHttpResponse], dict[str, Any]],
    response_headers: tuple[str, ...], error_schemas: Mapping[int, dict[str, Any]],
) -> dict[str, Any]:
    if not isinstance(response, RawHttpResponse) or not isinstance(
        response.status, int
    ):
        raise _BoundaryError("invalid_response")
    status = int(response.status)
    if not 200 <= status <= 599:
        raise _BoundaryError("invalid_response")
    if 300 <= status <= 399:
        raise _BoundaryError("redirect_disallowed")
    if status in error_schemas:
        body = _json_body(response, validator=_schema_validator(error_schemas[status]), project=True)
    elif status in (204, 205) or status >= 400:
        body = _no_content(response)
    else:
        body = decode_body(response)
    result: dict[str, Any] = {"status": status, "body": body}
    if response_headers:
        try:
            result["headers"] = project_response_headers(response_headers, response.headers)
        except (TypeError, ValueError):
            raise _BoundaryError("invalid_response") from None
    return result


def _no_content(_response: RawHttpResponse) -> dict[str, Any]:
    return {"kind": "no_content"}


def _binary_body(response: RawHttpResponse, *, media_type: str) -> dict[str, Any]:
    body = response.body
    if type(body) is not bytes:
        raise _BoundaryError("invalid_response")
    if len(body) > _MAX_BODY_BYTES:
        raise _BoundaryError("limit_exceeded")
    if not matches_content_type(response.content_type, media_type):
        raise _BoundaryError("response_contract_mismatch")
    return {
        "kind": "binary", "value": base64.b64encode(body).decode("ascii"),
        "media_type": media_type, "size": len(body),
    }


def _json_body(
    response: RawHttpResponse, *, validator: Draft202012Validator, project: bool
) -> dict[str, Any]:
    body = response.body
    if not isinstance(body, bytes):
        raise _BoundaryError("invalid_response")
    if len(body) > _MAX_BODY_BYTES:
        raise _BoundaryError("limit_exceeded")
    try:
        decoded = _copy_json(json.loads(body.decode("utf-8")))
    except RecursionError, ValueError:
        raise _BoundaryError("invalid_response") from None
    try:
        if project:
            decoded = project_response(validator.schema, decoded)
        validator.validate(decoded)
    except ArithmeticError, RecursionError, Unresolvable, ValidationError, ValueError:
        raise _BoundaryError("response_contract_mismatch") from None
    return {"kind": "json", "value": decoded}
