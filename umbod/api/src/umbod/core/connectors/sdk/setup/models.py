from dataclasses import dataclass, field
from typing import Literal, NotRequired, TypedDict
from uuid import UUID

from pydantic import ConfigDict

from umbod.core.connectors.setup import AttentionReason as AttentionReason, NeedsAttention, SetupFailure, SetupReceipt
from umbod.proxies import Model

from ..managed.catalog_models import ManagedConfigurationField
from ..managed.catalog_store import KeepSettings
from ..managed.http_authentication import SdkHttpAuthentication, SdkHttpAuthenticationType, SdkHttpOrigin
from ..managed.http_inventory import ManagedHttpTargetDeclaration
from ..settings import SettingType, SettingValue


class SetupField(TypedDict):
    name: str
    label: str
    required: bool
    type: SettingType
    choices: tuple[SettingValue, ...]
    min_length: NotRequired[int]
    max_length: NotRequired[int]
    minimum: NotRequired[int | float]
    maximum: NotRequired[int | float]


def setup_fields(fields: tuple[ManagedConfigurationField, ...]) -> tuple[SetupField, ...]:
    return tuple(_setup_field(item) for item in fields)


def _setup_field(item: ManagedConfigurationField) -> SetupField:
    result = SetupField(name=item.name, label=item.label, required=item.required, type=item.type, choices=item.choices)
    if item.min_length is not None and item.max_length is not None:
        result["min_length"] = item.min_length
        result["max_length"] = item.max_length
    if item.minimum is not None:
        result["minimum"] = item.minimum
    if item.maximum is not None:
        result["maximum"] = item.maximum
    return result


@dataclass(frozen=True, slots=True)
class HttpTargetProposal:
    target_id: str
    origin: str
    authentication_type: SdkHttpAuthenticationType
    action: Literal["configure", "replace"]


type TargetProposal = HttpTargetProposal
type BindingInput = SdkHttpAuthentication


@dataclass(frozen=True, slots=True)
class PrepareSetup:
    connector_id: UUID
    expected_active_revision_id: UUID
    targets: tuple[TargetProposal, ...]
    idempotency_key: UUID
    configuration: dict[str, SettingValue] | KeepSettings = field(repr=False)


class ProposedAuthentication(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    origin: SdkHttpOrigin
    authentication_type: SdkHttpAuthenticationType


class HttpTargetReview(ManagedHttpTargetDeclaration):
    origin: SdkHttpOrigin
    authentication_type: SdkHttpAuthenticationType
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
    configuration: dict[str, SettingValue] = field(repr=False)
    published: bool


@dataclass(frozen=True, slots=True)
class Ready(SetupReceipt):
    connector_id: UUID
    active_revision_id: UUID
    published: bool


type SetupStatus = WaitingForUser | Ready | NeedsAttention
type SetupResult = SetupStatus | SetupFailure
