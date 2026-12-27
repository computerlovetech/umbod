from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Literal
from uuid import UUID

from ..settings import SettingType, SettingValue

from .capabilities import ManagedCapabilities
from ..installed.models import SourceOrigin
from .target_inventory import InventoryKind, TargetDeclaration, TargetEvidence, TargetGroup


type ManagedStatus = Literal["unconfigured", "draft", "published", "unpublished"]
type ManagedAction = Literal["configure", "publish", "unpublish"]


def managed_status(*, configured: bool, published: bool, previously_published: bool) -> ManagedStatus:
    if published:
        return "published"
    if previously_published:
        return "unpublished"
    return "draft" if configured else "unconfigured"


@dataclass(frozen=True, slots=True)
class ManagedConnectorSummary:
    connector_id: UUID
    name: str
    description: str
    status: ManagedStatus
    configured: bool
    origin: SourceOrigin


@dataclass(frozen=True, slots=True)
class ManagedPermissionTarget:
    connector_id: UUID
    name: str
    capabilities: ManagedCapabilities


@dataclass(frozen=True, slots=True)
class ManagedInventoryAvailable:
    capabilities: ManagedCapabilities
    evidence: tuple[TargetEvidence, ...]

    def restore[D: TargetDeclaration](self, key: InventoryKind[D], descriptions: Mapping[str, str]) -> TargetGroup[D]:
        matches = [item for item in self.evidence if item.key is key]
        if len(matches) != 1:
            raise ValueError("Missing or duplicate managed target evidence")
        group = matches[0].restore(descriptions)
        if group.key is not key:
            raise ValueError("Invalid managed target evidence")
        return group


class ManagedInventoryUnavailable(Enum):
    NOT_SAVED = auto()


type ManagedInventory = ManagedInventoryAvailable | ManagedInventoryUnavailable


@dataclass(frozen=True, slots=True)
class ManagedConfigurationField:
    name: str
    label: str
    required: bool
    type: SettingType
    choices: tuple[SettingValue, ...]
    min_length: int | None
    max_length: int | None
    minimum: int | float | None
    maximum: int | float | None


class UnsavedConfiguration(Enum):
    NOT_SAVED = auto()


@dataclass(frozen=True, slots=True)
class SavedConfiguration:
    values: dict[str, SettingValue] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ManagedConnectorConfiguration:
    connector: ManagedConnectorSummary
    fields: tuple[ManagedConfigurationField, ...]
    configuration: SavedConfiguration | UnsavedConfiguration
    active_revision_id: str
    generation: str
    revision: str


class StaleConfiguration(Exception):
    pass


type ConfigurationFieldRejectionCode = Literal[
    "required_field", "invalid_type", "invalid_length", "invalid_choice", "invalid_value",
]


@dataclass(frozen=True, slots=True)
class ConfigurationFieldRejection:
    code: ConfigurationFieldRejectionCode
    field_name: str


@dataclass(frozen=True, slots=True)
class UnknownConfigurationFields:
    pass


type ConfigurationRejection = ConfigurationFieldRejection | UnknownConfigurationFields
type ConfigurationCheckResult = SavedConfiguration | ConfigurationRejection
