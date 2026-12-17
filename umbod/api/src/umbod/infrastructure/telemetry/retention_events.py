from dataclasses import dataclass
from enum import StrEnum


class ArchiveRetentionOutcome(StrEnum):
    FAILURE = "failure"
    RECOVERY = "recovery"


@dataclass(frozen=True)
class ArchiveRetentionEvent:
    outcome: ArchiveRetentionOutcome
    failed_attempts: int
