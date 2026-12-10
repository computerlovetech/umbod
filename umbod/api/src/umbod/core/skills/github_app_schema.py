from typing import cast
from uuid import UUID

from pydantic import ConfigDict, field_validator

from umbod.core.persistence import (
    Field,
    KeyCodec,
    PydanticJsonCodec,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
)
from umbod.proxies import Model

from .github_app_connections import GitHubAppConnectionDefinition


class GitHubAppConnectionKey(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    id: str

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if str(UUID(value)) != value:
            raise ValueError("Expected a canonical connection UUID")
        return value


class GitHubAppConnectionRow(GitHubAppConnectionKey):
    definition: GitHubAppConnectionDefinition


_IDENTITY = TableIdentity("skill_github_app_connections")
CONNECTION_ID = Field[GitHubAppConnectionRow, str](_IDENTITY, "id", TextCodec())
_DEFINITION = Field[GitHubAppConnectionRow, GitHubAppConnectionDefinition](
    _IDENTITY, "definition", PydanticJsonCodec(GitHubAppConnectionDefinition)
)
GITHUB_APP_CONNECTION_TABLE = Table(
    _IDENTITY,
    RowCodec(
        GitHubAppConnectionRow,
        cast(
            tuple[Field[GitHubAppConnectionRow, object], ...],
            (CONNECTION_ID, _DEFINITION),
        ),
    ),
    KeyCodec(
        GitHubAppConnectionKey,
        cast(tuple[Field[GitHubAppConnectionRow, object], ...], (CONNECTION_ID,)),
    ),
)
