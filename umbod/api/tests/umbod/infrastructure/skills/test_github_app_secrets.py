import json
from pathlib import Path
from uuid import uuid4

import pytest
from anyio import Path as AsyncPath
from cryptography.fernet import Fernet
from pydantic import SecretStr

from umbod.core.skills.github_app_connections import GitHubAppConnectionFailure
from umbod.infrastructure.skills.github_app_secrets import GitHubAppFilePrivateKeys

_UNAVAILABLE = GitHubAppConnectionFailure.STORAGE_UNAVAILABLE
_KEY = SecretStr("-----BEGIN PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----")


def test_constructing_key_storage_does_not_open_the_oauth_directory(
    tmp_path: Path,
) -> None:
    oauth_directory = tmp_path / "oauth"

    GitHubAppFilePrivateKeys(str(oauth_directory), Fernet.generate_key().decode())

    assert not oauth_directory.exists()


@pytest.mark.asyncio
async def test_unconfigured_key_storage_fails_without_creating_files(
    tmp_path: Path,
) -> None:
    oauth_directory = tmp_path / "oauth"
    store = GitHubAppFilePrivateKeys(str(oauth_directory), "")
    connection_id = uuid4()

    assert await store.load(connection_id) is _UNAVAILABLE
    assert await store.save(connection_id, _KEY) is _UNAVAILABLE
    assert not oauth_directory.exists()


@pytest.mark.asyncio
async def test_missing_credential_fails_closed(tmp_path: Path) -> None:
    store = GitHubAppFilePrivateKeys(str(tmp_path), Fernet.generate_key().decode())

    assert await store.load(uuid4()) is _UNAVAILABLE


@pytest.mark.asyncio
async def test_wrong_encryption_key_cannot_load_the_credential(tmp_path: Path) -> None:
    connection_id = uuid4()
    writer = GitHubAppFilePrivateKeys(str(tmp_path), Fernet.generate_key().decode())
    assert await writer.save(connection_id, _KEY) is True

    reader = GitHubAppFilePrivateKeys(str(tmp_path), Fernet.generate_key().decode())

    assert await reader.load(connection_id) is _UNAVAILABLE


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["plaintext", "malformed"])
async def test_unauthenticated_or_malformed_entry_is_rejected(
    tmp_path: Path, entry: str
) -> None:
    connection_id = uuid4()
    store = GitHubAppFilePrivateKeys(str(tmp_path), Fernet.generate_key().decode())
    assert await store.save(connection_id, _KEY) is True
    (credential,) = [
        path async for path in AsyncPath(tmp_path).glob("*/connections/*.json")
    ]
    assert _KEY.get_secret_value() not in await credential.read_text()

    forged = {
        "connection_id": str(connection_id),
        "private_key": _KEY.get_secret_value(),
    }
    contents = json.dumps({"value": forged}) if entry == "plaintext" else "{"
    await credential.write_text(contents)

    assert await store.load(connection_id) is _UNAVAILABLE


@pytest.mark.asyncio
async def test_encrypted_payload_cannot_be_rebound_to_another_connection(
    tmp_path: Path,
) -> None:
    first, second = uuid4(), uuid4()
    store = GitHubAppFilePrivateKeys(str(tmp_path), Fernet.generate_key().decode())
    assert await store.save(first, _KEY) is True
    (original,) = [
        path async for path in AsyncPath(tmp_path).glob("*/connections/*.json")
    ]
    assert await store.save(second, SecretStr("another key")) is True
    (target,) = {
        path async for path in AsyncPath(tmp_path).glob("*/connections/*.json")
    } - {original}

    await target.write_bytes(await original.read_bytes())

    assert await store.load(second) is _UNAVAILABLE
    assert await store.load(first) == _KEY
