from dataclasses import dataclass, field
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from umbod.core.connectors.setup import SetupFailure, SetupReceipt

from ..managed.catalog_models import ManagedConfigurationField
from ..managed.configuration_schema import CONFIGURATION_FIELD_PATTERN, MAX_CONFIGURATION_FIELDS, MAX_CONFIGURATION_VALUE_LENGTH
from ..managed.http_authentication import PortableHttpAuthenticationType


ConfigurationInput = Annotated[
    dict[
        Annotated[str, Field(pattern=f"^{CONFIGURATION_FIELD_PATTERN}$")],
        Annotated[str, Field(max_length=MAX_CONFIGURATION_VALUE_LENGTH)],
    ],
    Field(max_length=MAX_CONFIGURATION_FIELDS),
]


@dataclass(frozen=True, slots=True)
class PrepareHttpSetup:
    connector_id: UUID
    expected_active_revision_id: UUID
    target_id: str
    origin: str
    authentication_type: PortableHttpAuthenticationType
    idempotency_key: UUID
    configuration: dict[str, str] = field(repr=False)


@dataclass(frozen=True, slots=True)
class WaitingForUser(SetupReceipt):
    connector_id: UUID
    connector_name: str
    active_revision_id: UUID
    target_id: str
    description: str
    origin: str
    authentication_type: PortableHttpAuthenticationType
    needs_configuration: bool
    configuration_fields: tuple[ManagedConfigurationField, ...]
    configuration: dict[str, str] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Ready(SetupReceipt):
    connector_id: UUID


type AttentionReason = Literal["cancelled", "expired", "revision_changed", "binding_changed", "connector_unavailable"]


@dataclass(frozen=True, slots=True)
class NeedsAttention(SetupReceipt):
    reason: AttentionReason


type SetupStatus = WaitingForUser | Ready | NeedsAttention
type SetupResult = SetupStatus | SetupFailure
