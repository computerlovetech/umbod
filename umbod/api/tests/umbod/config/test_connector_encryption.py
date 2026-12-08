import base64
import hmac
from itertools import batched

import pytest

from umbod.config.defaults import (
    LOCAL_CONNECTOR_CONFIGURATION_SECRET,
    LOCAL_DOWNSTREAM_MCP_CREDENTIAL_SECRET,
)
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.config import ConnectorSecurityConfig
from umbod.config.connector_encryption import ConnectorCiphers


@pytest.mark.parametrize(
    "configured, configuration_key, downstream_key, bearer_available, oauth_available",
    [
        (" secret ", " secret ", " secret ", True, True),
        ("", LOCAL_CONNECTOR_CONFIGURATION_SECRET, LOCAL_DOWNSTREAM_MCP_CREDENTIAL_SECRET, False, True),
        (" \t", " \t", " \t", False, False),
    ],
)
def test_connector_ciphers_remain_compatible_with_legacy_keys(
    configured: str,
    configuration_key: str,
    downstream_key: str,
    bearer_available: bool,
    oauth_available: bool,
) -> None:
    ciphers = ConnectorCiphers.from_settings(ConnectorSecurityConfig(configuration_secret=configured))
    for legacy_key, selected in (
        (configuration_key, ciphers.configuration),
        (configured, ciphers.portable_http),
        (downstream_key, ciphers.downstream_mcp),
    ):
        legacy = AuthenticatedTextCipher(legacy_key)
        assert selected.decrypt(legacy.encrypt("existing credential")) == "existing credential"
        assert _read_legacy_v1(selected.encrypt("new credential"), legacy_key) == "new credential"
    assert ciphers.bearer_encryption_available is bearer_available
    assert ciphers.oauth_application_encryption_available is oauth_available


def test_configured_connector_cipher_is_shared_across_families() -> None:
    ciphers = ConnectorCiphers.from_settings(ConnectorSecurityConfig(configuration_secret="secret"))
    assert ciphers.configuration is ciphers.portable_http is ciphers.downstream_mcp


def _read_legacy_v1(ciphertext: str, secret: str) -> str:
    envelope = base64.urlsafe_b64decode(ciphertext)
    header, tag, body = envelope[:18], envelope[18:50], envelope[50:]
    assert header[:2] == b'v1'
    key = secret.encode('utf-8')
    assert hmac.compare_digest(tag, hmac.digest(key, header + body, 'sha256'))
    nonce = header[2:]
    plaintext = bytearray()
    for index, block in enumerate(batched(body, 32)):
        stream = hmac.digest(key, nonce + index.to_bytes(8, 'big'), 'sha256')
        plaintext.extend(value ^ mask for value, mask in zip(block, stream, strict=False))
    return plaintext.decode('utf-8')
