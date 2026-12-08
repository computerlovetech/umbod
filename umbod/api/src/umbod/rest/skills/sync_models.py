from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, NonNegativeInt

from umbod.core.skills.configuration import ConfigurationVersion
from umbod.core.skills.sources import (
    PublishedSkillSnapshot,
    SkillImportConflict,
    SkillImportPreview,
    SkillSnapshotDiff,
    SkillSourceReadFailure,
    SkillSourceState,
    UnpublishedSkillSource,
)
from umbod.proxies import Model


class SkillSyncFailureDetail(Model):
    code: (
        SkillImportConflict | SkillSourceReadFailure | Literal["internal_server_error"]
    )


class SkillSyncFailureResponse(Model):
    detail: SkillSyncFailureDetail


class PrepareSkillSyncRequest(Model):
    model_config = ConfigDict(extra="forbid")

    expected_configuration_version: ConfigurationVersion


class UnpublishedSkillSyncResponse(Model):
    kind: Literal["unpublished"]


class PublishedSkillSyncResponse(Model):
    kind: Literal["published"]
    configuration_version: ConfigurationVersion
    publication_version: ConfigurationVersion
    commit_id: str
    skill_count: NonNegativeInt

    @classmethod
    def from_snapshot(cls, published: PublishedSkillSnapshot) -> Self:
        return cls(
            kind="published",
            configuration_version=published.configuration_version,
            publication_version=published.publication_version,
            commit_id=published.snapshot.commit_id,
            skill_count=len(published.snapshot.skills),
        )


class SkillSyncStatusResponse(Model):
    configuration_version: ConfigurationVersion
    published: Annotated[
        PublishedSkillSyncResponse | UnpublishedSkillSyncResponse,
        Field(discriminator="kind"),
    ]

    @classmethod
    def from_state(cls, state: SkillSourceState) -> Self:
        published = state.published
        return cls(
            configuration_version=state.baseline.configuration_version,
            published=(
                UnpublishedSkillSyncResponse(kind="unpublished")
                if isinstance(published, UnpublishedSkillSource)
                else PublishedSkillSyncResponse.from_snapshot(published)
            ),
        )


class SkillSyncPreviewResponse(Model):
    candidate_id: UUID
    configuration_version: ConfigurationVersion
    publication_version: NonNegativeInt
    commit_id: str
    checked_at: datetime
    skill_count: NonNegativeInt
    diff: SkillSnapshotDiff

    @classmethod
    def from_preview(cls, preview: SkillImportPreview, checked_at: datetime) -> Self:
        return cls(
            candidate_id=UUID(preview.candidate_id),
            configuration_version=preview.baseline.configuration_version,
            publication_version=preview.baseline.publication_version,
            commit_id=preview.commit_id,
            checked_at=checked_at,
            skill_count=preview.skill_count,
            diff=preview.diff,
        )
