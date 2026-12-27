import json

import pytest

from umbod.core.configuration import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import AuthenticatedTextCipher


_V1 = (
    "djEAAQIDBAUGBwgJCgsMDQ4P8-WwvGDFy81dRh4z3Tmc--_X4bikKl74fgqFndMhujfSkHez1PaeNVzer"
    "--YJL5mvLWDTY6151iZ-My0dbWcChjUPpDiaxwpn3tG6xxpS2PkZstoUrUObMF-1g=="
)


def test_existing_v1_ciphertext_remains_readable() -> None:
    plaintext = AuthenticatedTextCipher("connector-secret").decrypt(_V1)
    assert json.loads(plaintext) == {"name": "Acme", "allowed_channel_ids": ["legacy-channel"]}


def test_wrong_key_cannot_read_existing_v1_ciphertext() -> None:
    with pytest.raises(ConnectorConfigurationDecryptionError):
        AuthenticatedTextCipher("wrong-key").decrypt(_V1)
