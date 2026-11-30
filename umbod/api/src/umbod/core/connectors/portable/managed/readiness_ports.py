from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Literal, Protocol
from uuid import UUID

from pydantic import JsonValue

from ..contracts import PortableHttpAccess, PreparedPortableConnector
from .catalog_models import ManagedToolInventory


@dataclass(frozen=True, slots=True)
class SavedConfigurationGeneration:
    generation: UUID
    values: dict[str, str] = field(repr=False)


class PortableReadinessMissing(Enum):
    NOT_READY = auto()


type SavedPortableReadiness = Literal["not_configured", "unchecked", "rejected", "ready"]


class ManagedPortableReadinessStore(Protocol):
    async def begin_configuration_check(
        self, connector_id: UUID,
    ) -> SavedConfigurationGeneration | PortableReadinessMissing: ...

    async def record_ready(self, connector_id: UUID, checked_generation: UUID) -> bool: ...

    async def record_rejected(self, connector_id: UUID, checked_generation: UUID) -> None: ...


class ManagedPortableInventoryReader(Protocol):
    async def read_tool_inventory(self, connector_id: UUID) -> ManagedToolInventory: ...


class ManagedPortablePreparationRuntime(Protocol):
    async def prepare(self, source: str) -> PreparedPortableConnector: ...

    async def check_configuration(
        self, connector: PreparedPortableConnector, configuration: dict[str, JsonValue], access: PortableHttpAccess,
    ) -> bool: ...
