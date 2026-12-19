from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Literal, Protocol
from uuid import UUID

from pydantic import JsonValue
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.persistence import ReadSession

from ..contracts import PreparedPortableConnector


@dataclass(frozen=True, slots=True)
class SavedConfigurationGeneration:
    generation: UUID
    values: dict[str, str] = field(repr=False)


class PortableReadinessMissing(Enum):
    NOT_READY = auto()


type SavedPortableReadiness = Literal["not_configured", "unchecked", "rejected", "ready"]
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


class ManagedPortableReadinessStore(Protocol):
    async def begin_configuration_check(
        self, connector_id: UUID,
    ) -> SavedConfigurationGeneration | PortableReadinessMissing: ...

    async def record_ready(self, connector_id: UUID, checked_generation: UUID) -> bool: ...

    async def record_rejected(self, connector_id: UUID, checked_generation: UUID) -> None: ...


class ManagedPortablePreparationRuntime(Protocol):
    async def prepare(self, source: str) -> PreparedPortableConnector: ...

    async def check_configuration(
        self, connector: PreparedPortableConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult: ...
