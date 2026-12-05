from enum import StrEnum
from typing import Annotated

from pydantic import (
    ConfigDict,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    field_validator,
)

from umbod.proxies import Model

from .models import Skill, SkillName


NonblankText = Annotated[str, StringConstraints(strict=True, pattern=r"\S")]


class GitSkillSource(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repository_url: NonblankText
    ref: NonblankText
    directory: NonblankText


class SkillSourceSnapshot(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    commit_id: NonblankText
    skills: tuple[Skill, ...]

    @field_validator("skills")
    @classmethod
    def validate_unique_names(cls, skills: tuple[Skill, ...]) -> tuple[Skill, ...]:
        if len({skill.name for skill in skills}) != len(skills):
            raise ValueError(
                "An imported snapshot cannot contain duplicate skill names"
            )
        return skills


class SkillSourceReadFailure(StrEnum):
    SOURCE_UNAVAILABLE = "source_unavailable"
    REF_NOT_FOUND = "ref_not_found"
    DIRECTORY_NOT_FOUND = "directory_not_found"
    INVALID_SKILL = "invalid_skill"
    DUPLICATE_SKILL_NAME = "duplicate_skill_name"


class SkillImportConflict(StrEnum):
    SOURCE_NOT_FOUND = "source_not_found"
    STALE_PREVIEW = "stale_preview"
    CANDIDATE_NOT_PENDING = "candidate_not_pending"


class SkillImportBaseline(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: NonblankText
    configuration_version: PositiveInt
    publication_version: NonNegativeInt


class PublishedSkillSnapshot(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: NonblankText
    configuration_version: PositiveInt
    publication_version: PositiveInt
    snapshot: SkillSourceSnapshot


class UnpublishedSkillSource(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SkillSourceState(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    baseline: SkillImportBaseline
    source: GitSkillSource
    published: PublishedSkillSnapshot | UnpublishedSkillSource


class SkillSnapshotDiff(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    added: tuple[SkillName, ...]
    changed: tuple[SkillName, ...]
    removed: tuple[SkillName, ...]


class SkillImportCandidate(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    baseline: SkillImportBaseline
    snapshot: SkillSourceSnapshot
    diff: SkillSnapshotDiff


class SkillImportPreview(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    candidate_id: NonblankText
    baseline: SkillImportBaseline
    commit_id: NonblankText
    diff: SkillSnapshotDiff
