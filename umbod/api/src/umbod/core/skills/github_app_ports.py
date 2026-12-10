from typing import Literal, Protocol

from pydantic import SecretStr

from .github_app_connections import (
    GitHubAppConnection,
    GitHubAppConnectionDefinition,
    GitHubAppConnectionFailure,
    GitHubAppCredentials,
)
from .ports import SkillSourceAccessChecker, SkillSourceReader
from .sources import SkillSourceReadFailure


class GitHubAppCredentialsReader(Protocol):
    async def credentials(
        self, connection_id: str
    ) -> GitHubAppCredentials | GitHubAppConnectionFailure: ...


class GitHubAppConnectionStore(Protocol):
    async def list_connections(
        self,
    ) -> tuple[GitHubAppConnection, ...] | GitHubAppConnectionFailure: ...

    async def get_connection(
        self, connection_id: str
    ) -> GitHubAppConnection | GitHubAppConnectionFailure: ...

    async def create(
        self, definition: GitHubAppConnectionDefinition, private_key: SecretStr
    ) -> GitHubAppConnection | GitHubAppConnectionFailure: ...

    async def replace_key(
        self, connection_id: str, private_key: SecretStr
    ) -> Literal[True] | GitHubAppConnectionFailure: ...


class GitHubAppConnectionVerifier(Protocol):
    async def verify_connection(
        self, credentials: GitHubAppCredentials
    ) -> Literal[True] | SkillSourceReadFailure: ...


class GitHubSkillSourceGateway(
    SkillSourceAccessChecker, SkillSourceReader, GitHubAppConnectionVerifier, Protocol
):
    pass
