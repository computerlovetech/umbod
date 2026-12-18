from dataclasses import asdict, dataclass, field
from hashlib import sha256
from json import dumps
from enum import Enum, auto
from typing import Literal
from uuid import UUID

from ..draft_validation.models import PortableToolDescription
from .models import ManagedHttpRequirement, ManagedHttpTargetDeclaration


@dataclass(frozen=True, slots=True)
class ManagedConnectorSummary:
    connector_id: UUID
    name: str
    description: str
    status: Literal["inactive"]
    configured: bool


@dataclass(frozen=True, slots=True)
class ManagedPermissionTool:
    operation_name: str
    description: str


@dataclass(frozen=True, slots=True)
class ManagedPermissionTarget:
    connector_id: UUID
    name: str
    tools: tuple[ManagedPermissionTool, ...]

    @property
    def tool_keys(self) -> tuple[str, ...]:
        return tuple(tool.operation_name for tool in self.tools)


@dataclass(frozen=True, slots=True)
class ManagedToolInventoryAvailable:
    tools: tuple[PortableToolDescription, ...]
    http_operations_sha256: str = ""
    token_headers: dict[str, dict[str, str]] = field(default_factory=dict)
    http_requirements: dict[str, ManagedHttpRequirement] = field(default_factory=dict)

    def http_target(self, target_id: str, description: str) -> ManagedHttpTargetDeclaration:
        requirement = self.http_requirements.get(target_id, ManagedHttpRequirement())
        return ManagedHttpTargetDeclaration(
            target_id=target_id, description=description, token_headers=self.token_headers.get(target_id, {}),
            authentication=requirement.authentication, scopes=requirement.scopes,
        )


class ManagedToolInventoryUnavailable(Enum):
    NOT_SAVED = auto()


type ManagedToolInventory = ManagedToolInventoryAvailable | ManagedToolInventoryUnavailable


@dataclass(frozen=True, slots=True)
class ManagedConfigurationField:
    name: str
    label: str
    required: bool
    min_length: int
    max_length: int
    choices: tuple[str, ...]


class UnsavedConfiguration(Enum):
    NOT_SAVED = auto()


@dataclass(frozen=True, slots=True)
class SavedConfiguration:
    values: dict[str, str] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ManagedConnectorConfiguration:
    connector: ManagedConnectorSummary
    fields: tuple[ManagedConfigurationField, ...]
    configuration: SavedConfiguration | UnsavedConfiguration
    active_revision_id: str
    generation: str

    @property
    def revision(self) -> str:
        values = self.configuration.values if isinstance(self.configuration, SavedConfiguration) else None
        payload = [str(self.connector.connector_id), self.active_revision_id, self.generation, [asdict(item) for item in self.fields], values]
        return sha256(dumps(payload, sort_keys=True).encode()).hexdigest()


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
type ConfigurationReplacementResult = ManagedConnectorConfiguration | ConfigurationRejection
