import asyncio
import json
from base64 import b64encode
from time import monotonic
from typing import Annotated, NotRequired, TypedDict
from urllib.parse import quote_plus, urlencode, urlsplit

import h11
from pydantic import Field, PositiveInt, TypeAdapter

from umbod.core.connectors.portable.managed.http_authentication import OAuth2PortableHttp, PortableBearerToken
from umbod.core.connectors.portable.oauth import (
    Admission, CachedOAuthTokenProvider, IssuedToken, OAuthTokenProvider, OAuthTokenUnavailable,
)

from .https import portable_tls_context, public_https_connection, response_events, send_request


_MAX_WIRE_BYTES = 64 * 1024


class _TokenResponse(TypedDict):
    access_token: PortableBearerToken
    token_type: str
    expires_in: NotRequired[Annotated[PositiveInt, Field(le=2**63 - 1)]]
    scope: NotRequired[str]


_RESPONSE = TypeAdapter(_TokenResponse)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs) or "error" in result:
        raise ValueError
    return result


def _invalid_constant(_value: str) -> object:
    raise ValueError


def _basic(credentials: OAuth2PortableHttp) -> str:
    client = quote_plus(credentials.client_id)
    secret = quote_plus(credentials.client_secret.get_secret_value())
    return b64encode(f"{client}:{secret}".encode("ascii")).decode("ascii")


def _parse_token(body: bytearray, credentials: OAuth2PortableHttp) -> IssuedToken:
    data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    response = _RESPONSE.validate_python(data, strict=True)
    if response["token_type"].lower() != "bearer":
        raise ValueError
    if "scope" in response and sorted(response["scope"].split(" ")) != credentials.scopes:
        raise ValueError
    token = response["access_token"]
    secret = credentials.client_secret.get_secret_value()
    protected = (credentials.client_id, quote_plus(credentials.client_id), secret, quote_plus(secret), _basic(credentials))
    if any(value in token.get_secret_value() for value in protected):
        raise ValueError
    return IssuedToken(token, response.get("expires_in", 0))


async def _response_body(reader: asyncio.StreamReader, protocol: h11.Connection) -> bytearray:
    body = bytearray()
    async for event in response_events(reader, protocol, _MAX_WIRE_BYTES):
        if isinstance(event, h11.Response):
            types = [v.partition(b";")[0].strip().lower() for k, v in event.headers if k == b"content-type"]
            if event.status_code != 200 or types != [b"application/json"]:
                raise ValueError
            if any(k == b"content-encoding" and v.lower() != b"identity" for k, v in event.headers):
                raise ValueError
        elif isinstance(event, h11.Data):
            body.extend(event.data)
    return body


def _request(credentials: OAuth2PortableHttp, host: str, path: str) -> tuple[h11.Request, bytes]:
    fields = {"grant_type": "client_credentials"}
    if credentials.scopes:
        fields["scope"] = " ".join(credentials.scopes)
    body = urlencode(fields).encode("ascii")
    headers = {
        "Host": host,
        "Authorization": f"Basic {_basic(credentials)}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Content-Length": str(len(body)),
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    return h11.Request(method="POST", target=path, headers=headers.items()), body


def oauth_token_provider() -> OAuthTokenProvider:
    tls = portable_tls_context()

    async def exchange(credentials: OAuth2PortableHttp, authorize: Admission) -> IssuedToken:
        endpoint = urlsplit(credentials.token_endpoint)
        denied = False
        try:
            async with public_https_connection(endpoint.netloc, tls) as (reader, writer):
                try:
                    await authorize()
                except Exception:
                    denied = True
                    raise
                message, body = _request(credentials, endpoint.netloc, endpoint.path)
                protocol = await send_request(writer, message, body)
                return _parse_token(await _response_body(reader, protocol), credentials)
        except Exception:
            if denied:
                raise
        raise OAuthTokenUnavailable()

    return CachedOAuthTokenProvider(exchange, monotonic)
