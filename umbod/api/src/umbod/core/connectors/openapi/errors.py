from dataclasses import dataclass
from typing import TypeAlias

from pydantic import ConfigDict

from umbod.proxies import Model

OpenApiIssueLocationPart: TypeAlias = str | int


class OpenApiValidationIssue(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    location: tuple[OpenApiIssueLocationPart, ...]
    message: str


@dataclass(frozen=True)
class OpenApiCandidateRejected:
    issues: tuple[OpenApiValidationIssue, ...]


class OpenApiImportPreparationRejected(ValueError):
    pass


@dataclass(frozen=True)
class OpenApiPermissionGrantConflict:
    connector_id: str
    removed_operation_ids: tuple[str, ...]
    affected_group_ids: tuple[str, ...]
