from typing import Literal, Self
from uuid import UUID

from pydantic import ConfigDict

from umbod.core.skills.configuration import (
    ConfigurationVersion,
    ConfiguredSkillSource,
    GitHubSourceConfig,
    GitHubSourceDefinition,
    SkillSourceConfigurationFailure,
    SourceName,
)
from umbod.core.skills.github_app_connections import GitHubAppConnectionFailure
from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.proxies import Model


class ReplaceGitHubSourceRequest(GitHubSourceDefinition):
    expected_configuration_version: ConfigurationVersion

    def definition(self) -> GitHubSourceDefinition:
        return GitHubSourceDefinition(
            name=self.name, type=self.type, config=self.config
        )


class SkillSourceIdentity(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    name: SourceName
    configuration_version: ConfigurationVersion


class SkillSourceResponse(SkillSourceIdentity):
    type: Literal["github"]
    config: GitHubSourceConfig

    @classmethod
    def from_configured(cls, configured: ConfiguredSkillSource) -> Self:
        definition = configured.source
        return cls(
            id=configured.id,
            configuration_version=configured.configuration_version,
            type=definition.type,
            name=definition.name,
            config=definition.config,
        )


class SkillSourceList(Model):
    items: tuple[SkillSourceResponse, ...]


class ValidationIssue(Model):
    path: str
    code: str


class ValidationFailure(Model):
    code: Literal["validation_error"]
    issues: tuple[ValidationIssue, ...]


class ValidationFailureResponse(Model):
    detail: ValidationFailure


class RepositoryAccessFailure(Model):
    code: SkillSourceReadFailure


class RepositoryAccessFailureResponse(Model):
    detail: RepositoryAccessFailure


class VersionConflictDetail(Model):
    code: Literal["skill_source_version_conflict"]
    current_configuration_version: ConfigurationVersion


class SourceFailureDetail(Model):
    code: (
        SkillSourceConfigurationFailure
        | GitHubAppConnectionFailure
        | Literal["internal_server_error"]
    )


class SourceFailureResponse(Model):
    detail: SourceFailureDetail


class ConflictResponse(Model):
    detail: VersionConflictDetail | SourceFailureDetail
