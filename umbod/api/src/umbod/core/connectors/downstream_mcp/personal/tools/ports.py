from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from .activation import ActivatePersonalTools, PersonalToolReview, PersonalTools
from .runtime_models import PersonalRuntimeAuthorizationQuery, PersonalToolResult
from .models import (
    AdmitPersonalTool,
    InvokePersonalTool,
    PersonalDiscoveryAdmission,
    PersonalToolAdmission,
    PersonalToolDiscoveryQuery,
    PersonalToolPolicy,
    PersonalToolPolicyReplacement,
    PersonalToolRecord,
    ReplacePersonalToolPolicy,
    SavePersonalToolObservation,
    UnconfiguredPersonalToolPolicy,
)


if TYPE_CHECKING:
    from ...stores.ports import ConnectorIdQuery


class PersonalToolDiscoveryReader(Protocol):
    async def read_discoverable(self, query: PersonalToolDiscoveryQuery) -> tuple[PersonalToolRecord, ...]: ...

    async def read_available(self, query: PersonalToolDiscoveryQuery) -> tuple[PersonalToolRecord, ...]: ...


class PersonalToolRuntime(Protocol):
    async def execute(self, command: InvokePersonalTool) -> PersonalToolResult: ...


class PersonalToolAdministration(Protocol):
    async def review(self, query: PersonalToolReview) -> PersonalTools: ...

    async def activate(self, command: ActivatePersonalTools) -> PersonalTools: ...


class PersonalToolPolicyStore(Protocol):
    async def active_contracts(self, query: ConnectorIdQuery) -> dict[str, str]: ...

    async def get(self, query: ConnectorIdQuery) -> PersonalToolPolicy | UnconfiguredPersonalToolPolicy: ...

    async def replace(self, command: ReplacePersonalToolPolicy) -> PersonalToolPolicyReplacement: ...

    async def delete_connector(self, connector_id: str) -> None: ...


class PersonalToolAccessStore(Protocol):
    async def admit_discovery(self, query: PersonalRuntimeAuthorizationQuery) -> PersonalDiscoveryAdmission: ...

    async def save_observation(self, command: SavePersonalToolObservation, clock: Callable[[], datetime]) -> None: ...

    async def admit(self, command: AdmitPersonalTool) -> PersonalToolAdmission: ...

    async def readmit(self, command: AdmitPersonalTool, authorization_revision: str) -> PersonalToolAdmission: ...
