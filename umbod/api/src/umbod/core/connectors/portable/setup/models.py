from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from ..managed.http_authentication import PortableHttpAuthenticationType


@dataclass(frozen=True, slots=True)
class PrepareHttpSetup:
    connector_id: UUID
    expected_active_revision_id: UUID
    target_id: str
    origin: str
    authentication_type: PortableHttpAuthenticationType
    idempotency_key: UUID


@dataclass(frozen=True, slots=True)
class SetupReceipt:
    setup_id: UUID
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class WaitingForUser(SetupReceipt):
    connector_id: UUID
    connector_name: str
    active_revision_id: UUID
    target_id: str
    description: str
    origin: str
    authentication_type: PortableHttpAuthenticationType
    needs_default_configuration: bool


@dataclass(frozen=True, slots=True)
class Ready(SetupReceipt):
    connector_id: UUID


type AttentionReason = Literal["cancelled", "expired", "revision_changed", "binding_changed", "connector_unavailable"]


@dataclass(frozen=True, slots=True)
class NeedsAttention(SetupReceipt):
    reason: AttentionReason


@dataclass(frozen=True, slots=True)
class SetupFailure:
    code: Literal["not_found", "idempotency_conflict", "ineligible", "configuration_failed", "unavailable", "write_unconfirmed"]


type SetupStatus = WaitingForUser | Ready | NeedsAttention
type SetupResult = SetupStatus | SetupFailure
