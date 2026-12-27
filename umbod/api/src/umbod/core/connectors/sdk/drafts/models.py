from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from ..source import ConnectorSource


@dataclass(frozen=True, slots=True)
class DraftAuthor:
    issuer: str = field(repr=False)
    subject: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class AdministratorDraftAuthor:
    author: DraftAuthor


type DraftValidationStatus = Literal["valid", "invalid", "inconclusive"]


@dataclass(frozen=True, slots=True)
class NoDraftValidation:
    pass


@dataclass(frozen=True, slots=True)
class StartOfDraftList:
    pass


@dataclass(frozen=True, slots=True)
class EndOfDraftPage:
    pass


@dataclass(frozen=True, slots=True)
class DraftValidationSummary:
    status: DraftValidationStatus
    profile_id: str


@dataclass(frozen=True, slots=True)
class DraftMetadata:
    draft_id: UUID
    visibility: Literal["shared"]
    head_revision_id: UUID
    source_sha256: str
    created_by: DraftAuthor
    head_authored_by: DraftAuthor
    validation: DraftValidationSummary | NoDraftValidation


@dataclass(frozen=True, slots=True)
class DraftHead:
    metadata: DraftMetadata
    source: ConnectorSource = field(repr=False)


@dataclass(frozen=True, slots=True)
class DraftPage:
    drafts: tuple[DraftMetadata, ...]
    next_after_draft_id: UUID | EndOfDraftPage


@dataclass(frozen=True, slots=True)
class DraftReceipt:
    draft_id: UUID
    revision_id: UUID
    source_sha256: str


@dataclass(frozen=True, slots=True)
class DraftHeadChanged:
    pass


type DraftAppendResult = DraftReceipt | DraftHeadChanged


@dataclass(frozen=True, slots=True)
class DraftRevision:
    receipt: DraftReceipt
    source: ConnectorSource = field(repr=False)
