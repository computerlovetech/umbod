from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID


REVIEW_SECONDS = 15 * 60
RETENTION_SECONDS = 24 * 60 * 60


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class SetupReceipt:
    setup_id: UUID
    expires_at: datetime


type AttentionReason = Literal["cancelled", "expired", "revision_changed", "binding_changed", "configuration_changed", "connector_unavailable"]


@dataclass(frozen=True, slots=True)
class NeedsAttention(SetupReceipt):
    reason: AttentionReason


@dataclass(frozen=True, slots=True)
class SetupFailure:
    code: Literal["not_found", "idempotency_conflict", "ineligible", "configuration_failed", "unavailable", "write_unconfirmed"]
