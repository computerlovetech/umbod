from typing import Literal
from uuid import UUID

import pytest
from pydantic import SecretStr

from umbod.core.persistence import Database
from umbod.core.skills.github_app_connections import (
    GitHubAppConnection,
    GitHubAppConnectionDefinition,
    GitHubAppConnectionFailure,
    GitHubAppCredentials,
)
from umbod.core.skills.github_app_private_key_port import PrivateKeyStorageFailure
from umbod.core.skills.github_app_store import DatabaseGitHubAppConnections

_DEFINITION = GitHubAppConnectionDefinition(
    name="team",
    repository_url="https://github.com/company/skills",
    repository_id=1,
    app_id=2,
    installation_id=3,
)
_PRIVATE_KEY = SecretStr(
    "-----BEGIN PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----"
)
_UNAVAILABLE = GitHubAppConnectionFailure.STORAGE_UNAVAILABLE


class _MemoryPrivateKeys:
    def __init__(self) -> None:
        self.keys: dict[UUID, SecretStr] = {}
        self.reads: list[UUID] = []
        self.fail_writes = False

    async def load(self, connection_id: UUID) -> SecretStr | PrivateKeyStorageFailure:
        self.reads.append(connection_id)
        return self.keys[connection_id] if connection_id in self.keys else _UNAVAILABLE

    async def save(
        self, connection_id: UUID, private_key: SecretStr
    ) -> Literal[True] | PrivateKeyStorageFailure:
        if self.fail_writes:
            return _UNAVAILABLE
        self.keys[connection_id] = private_key
        return True


@pytest.mark.asyncio
async def test_failed_key_write_does_not_publish_connection(database: Database) -> None:
    private_keys = _MemoryPrivateKeys()
    private_keys.fail_writes = True
    store = DatabaseGitHubAppConnections(database, private_keys)

    assert await store.create(_DEFINITION, _PRIVATE_KEY) is _UNAVAILABLE
    assert await store.list_connections() == ()


@pytest.mark.asyncio
async def test_metadata_does_not_read_keys(database: Database) -> None:
    private_keys = _MemoryPrivateKeys()
    store = DatabaseGitHubAppConnections(database, private_keys)
    created = await store.create(_DEFINITION, _PRIVATE_KEY)
    assert isinstance(created, GitHubAppConnection)
    private_keys.keys.clear()

    assert await store.list_connections() == (created,)
    assert await store.get_connection(str(created.id)) == created
    assert private_keys.reads == []


@pytest.mark.asyncio
async def test_rotation_recovers_a_connection_with_a_missing_key(
    database: Database,
) -> None:
    private_keys = _MemoryPrivateKeys()
    store = DatabaseGitHubAppConnections(database, private_keys)
    created = await store.create(_DEFINITION, _PRIVATE_KEY)
    assert isinstance(created, GitHubAppConnection)
    private_keys.keys.clear()
    connection_id = str(created.id)
    assert await store.credentials(connection_id) is _UNAVAILABLE

    replacement = SecretStr("replacement key")
    assert await store.replace_key(connection_id, replacement) is True
    assert await store.credentials(connection_id) == GitHubAppCredentials(
        connection=_DEFINITION, private_key=replacement
    )


@pytest.mark.asyncio
async def test_rotation_changes_only_the_selected_connection_key(
    database: Database,
) -> None:
    store = DatabaseGitHubAppConnections(database, _MemoryPrivateKeys())
    first = await store.create(_DEFINITION, _PRIVATE_KEY)
    second = await store.create(_DEFINITION, SecretStr("second key"))
    assert isinstance(first, GitHubAppConnection) and isinstance(
        second, GitHubAppConnection
    )

    replacement = SecretStr("replacement key")
    assert await store.replace_key(str(first.id), replacement) is True
    assert await store.get_connection(str(first.id)) == first
    assert await store.credentials(str(first.id)) == GitHubAppCredentials(
        connection=_DEFINITION, private_key=replacement
    )
    assert await store.credentials(str(second.id)) == GitHubAppCredentials(
        connection=_DEFINITION, private_key=SecretStr("second key")
    )
