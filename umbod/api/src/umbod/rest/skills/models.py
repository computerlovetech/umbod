from typing import Literal

from umbod.core.skills.configuration import (
    ConfigurationVersion,
    GitHubSourceDefinition,
    SkillSourceConfigurationFailure,
)
from umbod.core.skills.github_app_connections import GitHubAppConnectionFailure
from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.core.skills.summaries import SkillSourceResponse
from umbod.proxies import Model


class ReplaceGitHubSourceRequest(GitHubSourceDefinition):
    expected_configuration_version: ConfigurationVersion

    def definition(self) -> GitHubSourceDefinition:
        return GitHubSourceDefinition(
            name=self.name, type=self.type, config=self.config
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
