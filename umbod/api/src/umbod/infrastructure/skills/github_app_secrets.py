from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from anyio import to_thread
from key_value.aio.errors import BaseKeyValueError
from key_value.aio.protocols import AsyncKeyValue
from pydantic import ConfigDict, Field, SecretStr

from umbod.config.secret_derivation import derive_secret
from umbod.core.skills.github_app_connections import GitHubAppConnectionFailure
from umbod.core.skills.github_app_private_key_port import (
    GitHubAppPrivateKeyStore,
    PrivateKeyStorageFailure,
)
from umbod.infrastructure.key_value.encrypted_file import (
    create_encrypted_file_key_value,
)
from umbod.proxies import Model

_DIRECTORY = "skills-github-app-private-keys"
_COLLECTION = "connections"
_PURPOSE = "skills-github-app-private-keys-v1"
_UNAVAILABLE = GitHubAppConnectionFailure.STORAGE_UNAVAILABLE
_STORAGE_ERRORS = (BaseKeyValueError, KeyError, OSError, TypeError, ValueError)


class _PrivateKeyPayload(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    connection_id: UUID
    private_key: Annotated[SecretStr, Field(min_length=1, repr=False)]


class GitHubAppFilePrivateKeys:
    def __init__(self, directory: str, encryption_key: str) -> None:
        self._directory = directory
        self._encryption_key = SecretStr(encryption_key)

    def _open(self) -> AsyncKeyValue:
        encryption_key = self._encryption_key.get_secret_value()
        if not self._directory.strip() or not encryption_key.strip():
            raise ValueError("GitHub App key storage is not configured")
        return create_encrypted_file_key_value(
            Path(self._directory) / _DIRECTORY,
            derive_secret(encryption_key, _PURPOSE),
            require_encrypted_entries=True,
        )

    async def load(self, connection_id: UUID) -> SecretStr | PrivateKeyStorageFailure:
        try:
            store = await to_thread.run_sync(self._open)
            raw = await store.get(str(connection_id), collection=_COLLECTION)
            payload = _PrivateKeyPayload.model_validate(raw)
        except _STORAGE_ERRORS:
            return _UNAVAILABLE
        if payload.connection_id != connection_id:
            return _UNAVAILABLE
        return payload.private_key

    async def save(
        self, connection_id: UUID, private_key: SecretStr
    ) -> Literal[True] | PrivateKeyStorageFailure:
        try:
            payload = _PrivateKeyPayload(
                connection_id=connection_id, private_key=private_key
            )
            store = await to_thread.run_sync(self._open)
            await store.put(
                str(connection_id),
                {
                    "connection_id": str(payload.connection_id),
                    "private_key": payload.private_key.get_secret_value(),
                },
                collection=_COLLECTION,
            )
        except _STORAGE_ERRORS:
            return _UNAVAILABLE
        return True


def create_github_app_private_key_store(
    directory: str, encryption_key: str
) -> GitHubAppPrivateKeyStore:
    return GitHubAppFilePrivateKeys(directory, encryption_key)
