from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

from pydantic import JsonValue
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.persistence import ReadSession

from ..contracts import PreparedSdkConnector
from ..settings import SettingValue
from ..source import ConnectorSource

if TYPE_CHECKING:
    from .pinned_source import EffectiveSdkPin


@dataclass(frozen=True, slots=True)
class SavedConfigurationGeneration:
    generation: UUID
    values: dict[str, SettingValue] = field(repr=False)


class SdkReadinessMissing(Enum):
    NOT_READY = auto()


type SavedSdkReadiness = Literal["not_configured", "unchecked", "rejected", "ready"]
type ConfigurationReadinessRecheck = Literal["ready", "not_ready", "unavailable"]


class BindingStatus(Protocol):
    @property
    def version(self) -> UUID: ...

    @property
    def available(self) -> bool: ...


class TargetSnapshot(Protocol):
    @property
    def active_revision_id(self) -> UUID: ...

    @property
    def configured(self) -> Mapping[str, BindingStatus]: ...

    @property
    def ready(self) -> bool: ...


class BatchTargetReadiness(Protocol):
    async def ready_connectors(self, session: ReadSession, revisions: Mapping[str, str]) -> frozenset[str]: ...


class TargetReadinessReader(BatchTargetReadiness, Protocol):
    async def read_in_session(self, session: ReadSession, connector_id: UUID) -> TargetSnapshot: ...


class ManagedSdkReadinessStore(Protocol):
    async def read_status(self, connector_id: UUID) -> SavedSdkReadiness: ...

    async def begin_configuration_check(
        self, connector_id: UUID, expected_pin: "EffectiveSdkPin",
    ) -> SavedConfigurationGeneration | SdkReadinessMissing: ...

    async def record_ready(self, connector_id: UUID, checked_generation: UUID) -> bool: ...

    async def record_rejected(self, connector_id: UUID, checked_generation: UUID) -> None: ...


class ManagedSdkPreparationRuntime(Protocol):
    async def prepare(self, source: ConnectorSource) -> PreparedSdkConnector: ...

    async def check_configuration(
        self, connector: PreparedSdkConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult: ...
