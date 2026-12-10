from typing import Literal, Protocol
from uuid import UUID

from pydantic import SecretStr

from .github_app_connections import GitHubAppConnectionFailure

PrivateKeyStorageFailure = Literal[GitHubAppConnectionFailure.STORAGE_UNAVAILABLE]


class GitHubAppPrivateKeyStore(Protocol):
    async def load(
        self, connection_id: UUID
    ) -> SecretStr | PrivateKeyStorageFailure: ...

    async def save(
        self, connection_id: UUID, private_key: SecretStr
    ) -> Literal[True] | PrivateKeyStorageFailure: ...
