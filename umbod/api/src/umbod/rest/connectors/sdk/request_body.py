import json
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import BeforeValidator

from umbod.core.connectors.sdk.managed.http_authentication import MAX_SDK_TOKEN_LENGTH, MAX_SDK_TOKEN_SLOTS


MAX_AUTHENTICATION_BYTES = MAX_SDK_TOKEN_SLOTS * (6 * MAX_SDK_TOKEN_LENGTH + 512) + 4096


def _canonical_id(value: object) -> UUID:
    if not isinstance(value, str) or str(identifier := UUID(value)) != value:
        raise ValueError("Expected a canonical UUID")
    return identifier


CanonicalId = Annotated[UUID, BeforeValidator(_canonical_id)]


@dataclass(frozen=True, slots=True)
class RequestTooLarge:
    pass


async def read_bounded_body(request: Request, maximum_bytes: int) -> bytes | RequestTooLarge:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > maximum_bytes:
            return RequestTooLarge()
        body.extend(chunk)
    return bytes(body)


async def json_object(request: Request, maximum_bytes: int, *, too_large_code: str) -> object:
    body = await read_bounded_body(request, maximum_bytes)
    if isinstance(body, RequestTooLarge):
        raise HTTPException(422, detail={"code": too_large_code})
    return decode_json_object(body)


def decode_json_object(body: bytes) -> object:
    return json.loads(
        body.decode("utf-8"),
        object_pairs_hook=_unique_fields,
        parse_constant=_reject_constant,
    )


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate request key")
    return fields


def _reject_constant(_value: str) -> object:
    raise ValueError("Invalid request constant")
