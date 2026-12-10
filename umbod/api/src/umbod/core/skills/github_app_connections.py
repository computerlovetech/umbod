from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import ConfigDict, Field, SecretStr, field_validator

from umbod.proxies import Model

from .configuration import SourceName, validate_github_repository_url

GitHubNumericId = Annotated[int, Field(strict=True, gt=0, le=9_007_199_254_740_991)]


class GitHubAppConnectionDefinition(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    name: SourceName
    repository_url: Annotated[str, Field(max_length=256)]
    repository_id: GitHubNumericId
    app_id: GitHubNumericId
    installation_id: GitHubNumericId

    @field_validator("repository_url")
    @classmethod
    def validate_repository_url(cls, value: str) -> str:
        return validate_github_repository_url(value)


class GitHubAppConnection(GitHubAppConnectionDefinition):
    id: UUID


@dataclass(frozen=True)
class GitHubAppCredentials:
    connection: GitHubAppConnectionDefinition
    private_key: SecretStr = field(repr=False)


class GitHubAppConnectionFailure(StrEnum):
    NOT_FOUND = "github_app_connection_not_found"
    STORAGE_UNAVAILABLE = "github_app_connection_storage_unavailable"
