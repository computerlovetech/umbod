from pathlib import Path

import pytest
from anyio import Path as AsyncPath
from cryptography.fernet import Fernet
from pydantic import SecretStr

from tests.persistence_runtime import prepared_sqlite_runtime
from umbod.core.skills.github_app_connections import (
    GitHubAppConnection,
    GitHubAppConnectionDefinition,
    GitHubAppCredentials,
)
from umbod.core.skills.github_app_store import DatabaseGitHubAppConnections
from umbod.infrastructure import create_github_app_private_key_store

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


@pytest.mark.asyncio
async def test_metadata_and_keys_reopen_with_the_same_connection_id(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "umbod.sqlite3"
    oauth_directory = str(tmp_path / "oauth")
    encryption_key = Fernet.generate_key().decode()

    writer_runtime = await prepared_sqlite_runtime(database_path)
    try:
        private_keys = create_github_app_private_key_store(
            oauth_directory, encryption_key
        )
        writer = DatabaseGitHubAppConnections(writer_runtime.database, private_keys)
        created = await writer.create(_DEFINITION, _PRIVATE_KEY)
        assert isinstance(created, GitHubAppConnection)
        replacement = SecretStr("rotated-credential-fixture")
        assert await writer.replace_key(str(created.id), replacement) is True
    finally:
        await writer_runtime.shutdown()

    persisted = await AsyncPath(database_path).read_bytes()
    assert _PRIVATE_KEY.get_secret_value().encode() not in persisted
    assert replacement.get_secret_value().encode() not in persisted

    reader_runtime = await prepared_sqlite_runtime(database_path)
    try:
        reader = DatabaseGitHubAppConnections(
            reader_runtime.database,
            create_github_app_private_key_store(oauth_directory, encryption_key),
        )
        assert await reader.list_connections() == (created,)
        assert await reader.credentials(str(created.id)) == GitHubAppCredentials(
            connection=_DEFINITION, private_key=replacement
        )
    finally:
        await reader_runtime.shutdown()
