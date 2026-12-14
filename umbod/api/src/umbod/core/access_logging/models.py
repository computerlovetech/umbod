from enum import StrEnum
from typing import Annotated

from pydantic import ConfigDict, Field, StringConstraints

from umbod.proxies import Model


class AccessMethod(StrEnum):
    CONNECT = "CONNECT"
    DELETE = "DELETE"
    GET = "GET"
    HEAD = "HEAD"
    OPTIONS = "OPTIONS"
    PATCH = "PATCH"
    POST = "POST"
    PUT = "PUT"
    TRACE = "TRACE"
    OTHER = "OTHER"

    @classmethod
    def from_http_token(cls, token: str) -> "AccessMethod":
        return cls(token) if token in cls else cls.OTHER


class NoResponseStatus(StrEnum):
    NOT_SENT = "not_sent"


class NoRequestBodySize(StrEnum):
    NOT_OBSERVED = "not_observed"


RequestBodySize = Annotated[int, Field(strict=True, ge=0)] | NoRequestBodySize
RouteTemplate = Annotated[str, StringConstraints(max_length=512, pattern=r"^(?:unmatched|/[^?#\s]*)$")]
HttpStatus = Annotated[int, Field(strict=True, ge=100, le=599)]
ElapsedNanoseconds = Annotated[int, Field(strict=True, ge=0)]
ElapsedMilliseconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class AccessCorrelation(Model):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    request_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class TracedAccessCorrelation(AccessCorrelation):
    trace_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    span_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]


class AccessObservation(Model):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    method: AccessMethod
    route_template: RouteTemplate
    status_code: HttpStatus | NoResponseStatus
    elapsed_ns: ElapsedNanoseconds
    correlation: TracedAccessCorrelation | AccessCorrelation
    request_body_size: RequestBodySize
    client_disconnect_observed: bool


class AccessLogRecord(Model):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    method: AccessMethod
    route_template: RouteTemplate
    status_code: HttpStatus | NoResponseStatus
    duration_ms: ElapsedMilliseconds
    correlation: TracedAccessCorrelation | AccessCorrelation
    request_body_size: RequestBodySize
    client_disconnect_observed: bool
