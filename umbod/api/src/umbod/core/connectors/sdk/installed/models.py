from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import Literal
from uuid import UUID

from ..draft_validation.models import ValidatedManifestSnapshot
from ..drafts.models import DraftReceipt, DraftRevision


@dataclass(frozen=True, slots=True, order=True)
class InstalledKey:
    name: str
    directory: str


@dataclass(frozen=True, slots=True)
class InstalledPackage:
    name: str
    dist_info: str = field(repr=False)
    directories: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InstalledSelection:
    generation: int
    packages: tuple[InstalledPackage, ...]


class NoCandidate(Enum):
    NONE = "none"


class McpOrigin(Enum):
    MCP = "mcp"


type DeliveryStatus = Literal["current", "pending", "failed"]


@dataclass(frozen=True, slots=True)
class InstalledOrigin:
    key: InstalledKey
    draft_id: UUID
    connector_id: UUID
    generation: int
    selected: bool
    status: DeliveryStatus
    candidate: DraftReceipt | NoCandidate


type SourceOrigin = InstalledOrigin | McpOrigin


class InstalledOriginUnavailable(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class InstalledDelivery:
    key: InstalledKey
    revision: DraftRevision
    profile_id: str
    snapshot: ValidatedManifestSnapshot


@dataclass(frozen=True, slots=True)
class DeliveryFailure:
    key: InstalledKey
    code: Literal["unavailable", "invalid", "unsupported", "duplicate", "inconclusive"]


@dataclass(frozen=True, slots=True)
class InstalledBatch:
    generation: int
    selection_sha256: str
    snapshot_sha256: str
    outcomes: tuple[InstalledDelivery | DeliveryFailure, ...]


class ReconcileResult(StrEnum):
    APPLIED = "applied"
    UNCHANGED = "unchanged"
    STALE = "stale"
    CONFLICT = "conflict"
    UNAVAILABLE = "unavailable"
