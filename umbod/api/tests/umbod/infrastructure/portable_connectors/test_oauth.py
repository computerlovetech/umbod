import json
import socket
import ssl
from base64 import b64encode
from uuid import uuid4

import pytest
from pydantic import SecretStr

from tests.support.portable_https import ControlledNetwork
from umbod.core.connectors.portable.managed.http_authentication import OAuth2PortableHttp, PortableHttpAuthenticationKey
from umbod.core.connectors.portable.oauth import OAuthTokenUnavailable
from umbod.infrastructure import oauth_token_provider


_KEY = PortableHttpAuthenticationKey(uuid4(), uuid4(), "api")
_VERSION = uuid4()
_CREDENTIALS = OAuth2PortableHttp(
    origin="https://api.example.test", authentication_type="oauth2",
    token_endpoint="https://auth.example.test/oauth/token", client_id="client+id",
    client_secret=SecretStr("secret:/+&"), scopes=["write", "read:items"],
)
_BASIC = b64encode(b"client%2Bid:secret%3A%2F%2B%26")
_VALID = {"access_token": "issued-token", "token_type": "bEaReR"}


async def admit() -> None:
    pass


def response(payload: bytes) -> bytes:
    return b"HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\n\r\n" + payload


@pytest.mark.asyncio
async def test_exchange_uses_pinned_tls_form_encoded_basic_and_requested_scopes(network: ControlledNetwork) -> None:
    network.response = response(json.dumps({**_VALID, "scope": "write read:items", "expires_in": 300}).encode())
    token = await oauth_token_provider().access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    assert token == SecretStr("issued-token")
    assert network.lookups == [("auth.example.test.", 443, socket.SOCK_STREAM)]
    attempt, = network.attempts
    assert (attempt.address, attempt.hostname, attempt.port) == ("8.8.8.8", "auth.example.test", 443)
    assert attempt.flags == socket.AI_NUMERICHOST
    assert attempt.tls.check_hostname and attempt.tls.verify_mode == ssl.CERT_REQUIRED
    wire, = network.writers[0].writes
    assert wire.startswith(b"POST /oauth/token HTTP/1.1\r\nHost: auth.example.test\r\n")
    assert b"Authorization: Basic " + _BASIC + b"\r\n" in wire
    assert b"Content-Type: application/x-www-form-urlencoded\r\n" in wire
    assert wire.endswith(b"\r\n\r\ngrant_type=client_credentials&scope=read%3Aitems+write")
    assert network.writers[0].aborted


@pytest.mark.asyncio
async def test_empty_scope_omitted_and_missing_expiry_not_cached(network: ControlledNetwork) -> None:
    provider = oauth_token_provider()
    credentials = _CREDENTIALS.model_copy(update={"scopes": []})
    network.response = response(json.dumps(_VALID).encode())
    for _ in range(2):
        await provider.access_token(_KEY, _VERSION, credentials, admit)
    assert len(network.attempts) == 2
    assert network.writers[0].writes[0].endswith(b"\r\n\r\ngrant_type=client_credentials")


@pytest.mark.asyncio
async def test_revocation_after_tls_propagates_without_sending_credentials(network: ControlledNetwork) -> None:
    async def revoked() -> None:
        assert len(network.attempts) == 1
        raise PermissionError("revoked")

    with pytest.raises(PermissionError, match="revoked"):
        await oauth_token_provider().access_token(_KEY, _VERSION, _CREDENTIALS, revoked)
    assert network.writers[0].aborted
    assert not network.writers[0].writes


@pytest.mark.asyncio
async def test_mixed_private_and_public_dns_is_rejected_before_connection(network: ControlledNetwork) -> None:
    network.answers = ("8.8.8.8", "127.0.0.1")
    with pytest.raises(OAuthTokenUnavailable):
        await oauth_token_provider().access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    assert not network.attempts


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    {"token_type": "Basic"}, {"access_token": ""}, {"access_token": "unsafe\r\n"},
    {"access_token": _BASIC.decode()},
    {"expires_in": 10**400}, {"expires_in": True}, {"expires_in": -1}, {"expires_in": "300"}, {"expires_in": None},
    {"scope": "write"}, {"scope": "write read:items more"}, {"scope": None}, {"error": "failed"},
])
async def test_invalid_token_response_is_sanitized_without_retry(
    network: ControlledNetwork, invalid: dict[str, object],
) -> None:
    network.response = response(json.dumps({**_VALID, **invalid}).encode())
    with pytest.raises(OAuthTokenUnavailable) as failure:
        await oauth_token_provider().access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    assert str(failure.value) == "OAuth token unavailable"
    assert failure.value.__context__ is None
    assert len(network.attempts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reflected", ["secret", "client+id"])
async def test_rejects_credential_echoed_in_token(network: ControlledNetwork, reflected: str) -> None:
    credentials = _CREDENTIALS.model_copy(update={"client_secret": SecretStr("secret")})
    network.response = response(json.dumps({**_VALID, "access_token": f"prefix-{reflected}-suffix"}).encode())
    with pytest.raises(OAuthTokenUnavailable):
        await oauth_token_provider().access_token(_KEY, _VERSION, credentials, admit)


@pytest.mark.asyncio
async def test_stalled_response_is_aborted_without_retry(network: ControlledNetwork) -> None:
    network.stall_response = True
    with pytest.raises(OAuthTokenUnavailable):
        await oauth_token_provider().access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    assert len(network.attempts) == 1
    assert network.writers[0].aborted


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", [
    b"HTTP/1.1 302 Found\r\nLocation: https://other.example.test/\r\n\r\n",
    b"HTTP/1.1 401 Unauthorized\r\n\r\nsecret",
    response(b"not-json"), response(b"{}"),
    response(b'{"token_type":"Bearer","access_token":"one","access_token":"two"}'),
    response(json.dumps({**_VALID, "extra": "x" * 65536}).encode()),
    response(json.dumps({**_VALID, "access_token": "x" * 4097}).encode()),
])
async def test_exchange_rejects_bad_wire_responses_without_redirects_or_retries(
    network: ControlledNetwork, wire: bytes,
) -> None:
    network.response = wire
    with pytest.raises(OAuthTokenUnavailable):
        await oauth_token_provider().access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    assert len(network.attempts) == 1
    assert network.writers[0].aborted
