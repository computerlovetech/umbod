import re
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, StrictInt, StringConstraints, field_validator

from umbod.proxies import Model

from .sources import GitSkillSource

SourceName = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=120),
]
ConfigurationVersion = Annotated[StrictInt, Field(ge=1, le=2**63 - 1)]
GitHubAppConnectionId = Annotated[
    str,
    StringConstraints(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"),
]
_GITHUB_REPOSITORY_URL = re.compile(
    r"https://github\.com/(?P<owner>[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?)/(?P<repo>[a-z0-9_.-]{1,100})/?",
    re.IGNORECASE | re.ASCII,
)


def validate_github_repository_url(url: str) -> str:
    match = _GITHUB_REPOSITORY_URL.fullmatch(url)
    if match is None:
        raise ValueError("An HTTPS GitHub repository URL is required")
    repo = match["repo"]
    if repo in {".", ".."} or repo.lower().endswith(".git"):
        raise ValueError("An HTTPS GitHub repository URL is required")
    return f"https://github.com/{match['owner']}/{repo}"


class PublicRepositoryAccess(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["public"]


class GitHubAppRepositoryAccess(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["github_app"]
    connection_id: GitHubAppConnectionId


RepositoryAccess = Annotated[
    PublicRepositoryAccess | GitHubAppRepositoryAccess, Field(discriminator="type")
]


class GitHubSourceConfig(GitSkillSource):
    repository_url: Annotated[
        str,
        StringConstraints(strict=True, max_length=256),
        Field(description="HTTPS github.com repository URL, without a .git suffix."),
    ]
    ref: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=255)]
    directory: Annotated[
        str, StringConstraints(strict=True, min_length=1, max_length=1024)
    ]
    access: RepositoryAccess

    @field_validator("repository_url")
    @classmethod
    def validate_repository(cls, url: str) -> str:
        return validate_github_repository_url(url)

    @field_validator("ref")
    @classmethod
    def validate_ref(cls, ref: str) -> str:
        if (
            ref == "@"
            or ref.startswith("-")
            or ref.endswith(".")
            or any(token in ref for token in ("..", "@{"))
            or any(
                char.isspace()
                or ord(char) < 32
                or ord(char) == 127
                or char in "~^:?*[\\"
                for char in ref
            )
            or any(
                not part or part.startswith(".") or part.endswith(".lock")
                for part in ref.split("/")
            )
        ):
            raise ValueError("A Git branch, tag, or commit is required")
        return ref

    @field_validator("directory")
    @classmethod
    def validate_directory(cls, directory: str) -> str:
        if directory != "." and (
            any(
                part in {"", ".", ".."} or part != part.strip()
                for part in directory.split("/")
            )
            or any(
                ord(char) < 32 or ord(char) == 127 or char in "\\:"
                for char in directory
            )
        ):
            raise ValueError("Use a repository-relative directory, or '.' for the root")
        return directory


class GitHubSourceDefinition(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: SourceName
    type: Literal["github"]
    config: GitHubSourceConfig


SkillSourceDefinition = Annotated[GitHubSourceDefinition, Field(discriminator="type")]


class ConfiguredSkillSource(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    configuration_version: ConfigurationVersion
    source: SkillSourceDefinition


class SkillSourceVersionConflict(Model):
    current_configuration_version: ConfigurationVersion


class SkillSourceConfigurationFailure(StrEnum):
    NOT_FOUND = "skill_source_not_found"
    TYPE_CHANGE = "skill_source_type_immutable"
    STORAGE_UNAVAILABLE = "skill_source_storage_unavailable"
