from dataclasses import dataclass
from typing import Literal
from uuid import UUID

import httpx2

from live_runtime_tests.support.mcp import checked
from live_runtime_tests.support.sdk import CATALOG, INVENTORY
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.identity.sdk import sdk_permission_id


@dataclass(frozen=True, slots=True)
class InstalledEcho:
    identifier: UUID

    @property
    def permission_id(self) -> str:
        return sdk_permission_id(self.identifier)

    @property
    def reference(self) -> dict[str, str]:
        return {"connector_kind": "sdk", "connector_id": self.permission_id}

    @property
    def path(self) -> str:
        return f"{CATALOG}/{self.identifier}"

    @property
    def tool(self) -> str:
        return sdk_public_tool_name(self.identifier, "test", "echo")

    def grant(self, status: Literal["enabled", "disabled"]) -> dict[str, str]:
        return {
            "connector_id": self.permission_id, "capability_kind": "tool", "capability_key": "echo",
            "permission_status": status,
        }


def installed_echo(client: httpx2.Client) -> InstalledEcho:
    sections = checked(client.get(INVENTORY))["items"]
    row, = [item for section in sections for item in section["connectors"] if item.get("installation")]
    origin = row["installation"]
    assert (origin["distribution"], origin["directory"], origin["delivery_status"]) == ("kind-echo", "echo", "current")
    assert row["display_name"] == "Kind Runtime Test Connector"
    return InstalledEcho(UUID(row["id"]))
