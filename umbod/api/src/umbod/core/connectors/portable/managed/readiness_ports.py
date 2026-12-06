from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Literal, Protocol
from uuid import UUID

from pydantic import JsonValue
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from ..contracts import PreparedPortableConnector


@dataclass(frozen=True, slots=True)
class SavedConfigurationGeneration:
    generation: UUID
    values: dict[str, str] = field(repr=False)


class PortableReadinessMissing(Enum):
    NOT_READY = auto()


type SavedPortableReadiness = Literal["not_configured", "unchecked", "rejected", "ready"]
type ConfigurationReadinessRecheck = Literal["ready", "not_ready", "unavailable"]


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
