from dataclasses import dataclass, field
from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from umbod.core.connectors.setup import AttentionReason as AttentionReason, NeedsAttention, SetupFailure, SetupReceipt
from umbod.proxies import Model

from ..managed.catalog_models import ManagedConfigurationField
from ..managed.configuration_schema import CONFIGURATION_FIELD_PATTERN, MAX_CONFIGURATION_FIELDS, MAX_CONFIGURATION_VALUE_LENGTH
from ..managed.http_authentication import PortableHttpAuthentication, PortableHttpAuthenticationType, PortableHttpOrigin
from ..managed.http_inventory import ManagedHttpTargetDeclaration


ConfigurationInput = Annotated[
    dict[
        Annotated[str, Field(pattern=f"^{CONFIGURATION_FIELD_PATTERN}$")],
        Annotated[str, Field(max_length=MAX_CONFIGURATION_VALUE_LENGTH)],
    ],
    Field(max_length=MAX_CONFIGURATION_FIELDS),
]


@dataclass(frozen=True, slots=True)
class HttpTargetProposal:
    target_id: str
    origin: str
    authentication_type: PortableHttpAuthenticationType
    action: Literal["configure", "replace"]


type TargetProposal = HttpTargetProposal
type BindingInput = PortableHttpAuthentication


@dataclass(frozen=True, slots=True)
class PrepareSetup:
    connector_id: UUID
    expected_active_revision_id: UUID
    targets: tuple[TargetProposal, ...]
    idempotency_key: UUID
    configuration: dict[str, str] = field(repr=False)


class ProposedAuthentication(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    origin: PortableHttpOrigin
    authentication_type: PortableHttpAuthenticationType


class HttpTargetReview(ManagedHttpTargetDeclaration):
    origin: PortableHttpOrigin
    authentication_type: PortableHttpAuthenticationType
    action: Literal["configure", "replace"]


type TargetReview = HttpTargetReview


@dataclass(frozen=True, slots=True)
class WaitingForUser(SetupReceipt):
    connector_id: UUID
    connector_name: str
    active_revision_id: UUID
    targets: tuple[TargetReview, ...]
    needs_configuration: bool
    configuration_fields: tuple[ManagedConfigurationField, ...]
    configuration: dict[str, str] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Ready(SetupReceipt):
    connector_id: UUID
    active_revision_id: UUID


type SetupStatus = WaitingForUser | Ready | NeedsAttention
type SetupResult = SetupStatus | SetupFailure
