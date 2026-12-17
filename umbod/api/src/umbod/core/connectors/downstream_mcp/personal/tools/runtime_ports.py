from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from umbod.core.connectors.downstream_mcp.personal.connections import RejectPersonalAuthorization

from .models import PersonalDiscoveryAdmission, PersonalToolAdmission
from .runtime_models import PersonalRuntimeTarget, PersonalToolCall, PersonalToolInventory, PersonalToolResult


class PersonalRenewal(Protocol):
    async def renew(self, connector_id: str, expected_revision: str) -> str: ...


class PersonalRuntimeCredentialSource(Protocol):
    async def acquire(
        self, admission: PersonalDiscoveryAdmission | PersonalToolAdmission, clock: Callable[[], datetime]
    ) -> PersonalRuntimeTarget: ...

    async def reject_authorization(self, command: RejectPersonalAuthorization) -> None: ...


class PersonalMcpTransport(Protocol):
    async def list_tools(self, target: PersonalRuntimeTarget) -> PersonalToolInventory: ...

    async def call_tool(self, command: PersonalToolCall) -> PersonalToolResult: ...
